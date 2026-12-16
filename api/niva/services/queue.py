"""Redis/Celery queue helpers with idempotency, caching, and dead-letter logging."""

from __future__ import annotations

import hashlib
import logging
import os
import threading
import time
from typing import Any, Callable

logger = logging.getLogger("niva.queue")

_LOCAL_CLAIMS: dict[str, float] = {}
_LOCAL_EMBED_CACHE: dict[str, tuple[float, list[float]]] = {}
_LOCK = threading.Lock()


def _redis_client():
    url = os.getenv("CELERY_BROKER_URL", "redis://127.0.0.1:6379/0").strip()
    if not url:
        return None
    try:
        import redis

        client = redis.Redis.from_url(url, socket_connect_timeout=0.5, socket_timeout=0.5)
        client.ping()
        return client
    except Exception:
        return None


def claim_once(key: str, *, ttl: int = 86400) -> bool:
    """Idempotency lock: True if this key has not been claimed within ``ttl`` seconds."""
    client = _redis_client()
    if client is not None:
        try:
            return bool(client.set(f"niva:claim:{key}", "1", nx=True, ex=ttl))
        except Exception:
            pass
    now = time.time()
    with _LOCK:
        expired = [k for k, exp in _LOCAL_CLAIMS.items() if exp <= now]
        for k in expired:
            _LOCAL_CLAIMS.pop(k, None)
        if key in _LOCAL_CLAIMS:
            return False
        _LOCAL_CLAIMS[key] = now + ttl
        return True


def clear_claims() -> None:
    """Test helper."""
    with _LOCK:
        _LOCAL_CLAIMS.clear()


def get_cached_embedding(query: str) -> list[float] | None:
    """Short-TTL query embedding cache (Redis with in-memory fallback)."""
    h = hashlib.sha256((query or "").encode("utf-8")).hexdigest()[:32]
    client = _redis_client()
    if client is not None:
        try:
            import json

            raw = client.get(f"niva:emb:{h}")
            if raw:
                val = json.loads(raw)
                if isinstance(val, list):
                    return val
        except Exception:
            pass
    now = time.time()
    with _LOCK:
        hit = _LOCAL_EMBED_CACHE.get(h)
        if hit and hit[0] > now:
            return hit[1]
        _LOCAL_EMBED_CACHE.pop(h, None)
    return None


def set_cached_embedding(query: str, vec: list[float], *, ttl: int = 600) -> None:
    if not vec:
        return
    h = hashlib.sha256((query or "").encode("utf-8")).hexdigest()[:32]
    client = _redis_client()
    if client is not None:
        try:
            import json

            client.setex(f"niva:emb:{h}", ttl, json.dumps(vec))
            return
        except Exception:
            pass
    with _LOCK:
        if len(_LOCAL_EMBED_CACHE) > 256:
            _LOCAL_EMBED_CACHE.clear()
        _LOCAL_EMBED_CACHE[h] = (time.time() + ttl, list(vec))


def record_failed_job(
    *,
    task_name: str,
    queue: str = "default",
    user_id: int | None = None,
    args: list[Any] | None = None,
    kwargs: dict[str, Any] | None = None,
    error: str = "",
    retries: int = 0,
) -> None:
    """Persist exhausted background tasks into ``NivaFailedJob``."""
    try:
        from api.models import NivaFailedJob

        NivaFailedJob.objects.create(
            task_name=task_name[:160],
            queue=queue[:40],
            user_id=user_id,
            args=list(args or []),
            kwargs=dict(kwargs or {}),
            error=(error or "")[:2000],
            retries=int(retries or 0),
        )
    except Exception as exc:
        logger.warning("Failed to write NivaFailedJob: %s", exc)


def dispatch_task(
    celery_task: Any,
    fallback_fn: Callable[..., Any],
    *args: Any,
    use_queue: bool = False,
    queue: str = "default",
    user_id: int | None = None,
    **kwargs: Any,
) -> bool:
    """Enqueue on Celery when enabled and broker reachable; otherwise run safely."""
    if use_queue and celery_task is not None:
        try:
            celery_task.apply_async(args=args, kwargs=kwargs, queue=queue)
            return True
        except Exception as exc:
            logger.warning("Celery dispatch failed (%s); falling back inline: %s", queue, exc)
    try:
        fallback_fn(*args, **kwargs)
        return True
    except Exception as exc:
        record_failed_job(
            task_name=getattr(fallback_fn, "__name__", "unknown"),
            queue=queue,
            user_id=user_id,
            args=list(args),
            kwargs=kwargs,
            error=str(exc),
        )
        return False
