"""Single place for Gemini text, JSON, embeddings, and function-calling via ``google-genai``.

Every call returns ``None`` / ``[]`` on failure (quota, network, no key) and logs
the error clearly so callers can surface honest error messages instead of
canned fake replies.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

logger = logging.getLogger("niva.llm")

DEFAULT_FALLBACK_MODEL = "gemini-2.5-flash-lite"


class LLMUnavailableError(RuntimeError):
    """Raised when primary + fallback LLM calls fail."""


_blocked_until: float = 0.0
_BLOCK_SECONDS = 60
STATS: dict[str, int] = {
    "calls": 0,
    "failures": 0,
    "skipped": 0,
    "retries": 0,
    "fallbacks": 0,
}


def snapshot_stats() -> dict[str, int]:
    return dict(STATS)


def router_model() -> str:
    return os.getenv("NIVA_ROUTER_MODEL", "").strip() or _model_name()


def fallback_model() -> str:
    return os.getenv("NIVA_FALLBACK_MODEL", DEFAULT_FALLBACK_MODEL).strip() or DEFAULT_FALLBACK_MODEL


def _api_key() -> str:
    from api.assistant_service import _env

    return _env("GEMINI_API_KEY")


def _model_name() -> str:
    from api.assistant_service import CHAT_MODEL

    return CHAT_MODEL


def _embed_model_name() -> str:
    from api.assistant_service import EMBED_MODEL

    return EMBED_MODEL


def available() -> bool:
    return bool(_api_key()) and time.time() >= _blocked_until


def _note_failure(exc: Exception, *, request_id: str = "") -> None:
    global _blocked_until
    text = str(exc)
    STATS["failures"] += 1
    if "429" in text or "RESOURCE_EXHAUSTED" in text or "quota" in text.lower():
        _blocked_until = time.time() + _BLOCK_SECONDS
    logger.warning("niva_llm failed request_id=%s err=%s", request_id or "-", text[:240])


def _is_transient_error(exc: Exception) -> bool:
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return True
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code in (429, 500, 502, 503, 504):
        return True
    text = f"{type(exc).__name__} {exc}".lower()
    return any(
        k in text
        for k in (
            "503",
            "429",
            "502",
            "504",
            "unavailable",
            "resource_exhausted",
            "overloaded",
            "rate limit",
            "timeout",
            "timed out",
            "connection",
            "reset by peer",
            "temporary",
            "eof",
        )
    )


def _retry_after_seconds(exc: Exception, default: float = 1.0) -> float:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None) if resp is not None else None
    raw = None
    if headers and hasattr(headers, "get"):
        raw = headers.get("Retry-After") or headers.get("retry-after")
    if raw is None:
        m = re.search(
            r"(?:retry[- ]?after|retry\s+in)[:=\s]+(\d+(?:\.\d+)?)\s*s?",
            str(exc),
            re.I,
        )
        if m:
            raw = m.group(1)
    if raw is not None:
        try:
            val = float(str(raw).strip())
            return max(0.05, min(10.0, val))
        except (TypeError, ValueError):
            pass
    return default


def _invoke_with_resilience(
    invoke_fn,
    *,
    primary_model: str,
    request_id: str = "",
    raise_on_error: bool = False,
) -> tuple[bool, Any, Exception | None]:
    """Run ``invoke_fn(model_name)``, retrying once on transient error, then falling back."""
    try:
        return True, invoke_fn(primary_model), None
    except Exception as exc1:  # noqa: BLE001
        last_exc: Exception = exc1
        if _is_transient_error(exc1):
            STATS["retries"] += 1
            delay = _retry_after_seconds(exc1, default=1.0)
            logger.warning(
                "niva_llm retry request_id=%s model=%s delay=%.2fs err=%s",
                request_id or "-",
                primary_model,
                delay,
                str(exc1)[:180],
            )
            time.sleep(delay)
            try:
                return True, invoke_fn(primary_model), None
            except Exception as exc2:  # noqa: BLE001
                last_exc = exc2
            fb = fallback_model()
            if fb and fb != primary_model:
                STATS["fallbacks"] += 1
                logger.warning(
                    "niva_llm fallback request_id=%s from=%s to=%s err=%s",
                    request_id or "-",
                    primary_model,
                    fb,
                    str(last_exc)[:180],
                )
                try:
                    return True, invoke_fn(fb), None
                except Exception as exc3:  # noqa: BLE001
                    last_exc = exc3
        _note_failure(last_exc, request_id=request_id)
        if raise_on_error:
            raise LLMUnavailableError(
                f"{type(last_exc).__name__}: {str(last_exc)[:200]}"
            ) from last_exc
        return False, None, last_exc


def generate_text(
    prompt: str,
    *,
    system: str | None = None,
    temperature: float = 0.4,
    json_mode: bool = False,
    timeout: int = 40,
    model_name: str | None = None,
    request_id: str = "",
    raise_on_error: bool = False,
) -> str | None:
    if not available():
        STATS["skipped"] += 1
        if raise_on_error:
            raise LLMUnavailableError("Gemini API unavailable or temporarily cooling down")
        return None
    STATS["calls"] += 1
    key = _api_key()
    model = (model_name or "").strip() or _model_name()
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(timeout=timeout * 1000),
        )
    except Exception as exc:
        _note_failure(exc, request_id=request_id)
        if raise_on_error:
            raise LLMUnavailableError("Gemini client could not be initialized") from exc
        return None
    cfg: dict[str, Any] = {
        "temperature": temperature,
        "thinking_config": types.ThinkingConfig(thinking_budget=0),
    }
    if system:
        cfg["system_instruction"] = system
    if json_mode:
        cfg["response_mime_type"] = "application/json"
    gen_cfg = types.GenerateContentConfig(**cfg)

    def _call(target_model: str) -> str | None:
        resp = client.models.generate_content(
            model=target_model,
            contents=prompt,
            config=gen_cfg,
        )
        return (getattr(resp, "text", None) or "").strip() or None

    ok, value, _err = _invoke_with_resilience(
        _call,
        primary_model=model,
        request_id=request_id,
        raise_on_error=raise_on_error,
    )
    return value if ok else None


def parse_json(text: str | None) -> Any:
    """Parse a JSON object/array out of model text (tolerates fences)."""
    if not text:
        return None
    cleaned = re.sub(r"^```(?:json)?\s*", "", text.strip(), flags=re.I)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    for pat in (r"\{[\s\S]*\}", r"\[[\s\S]*\]"):
        m = re.search(pat, cleaned)
        if m:
            raw = re.sub(r",\s*([}\]])", r"\1", m.group(0))
            try:
                return json.loads(raw)
            except Exception:
                continue
    return None


def generate_json(prompt: str, **kwargs: Any) -> Any:
    return parse_json(generate_text(prompt, json_mode=True, **kwargs))


def generate_function_calls(
    prompt: str,
    *,
    tools: list[Any],
    system: str | None = None,
    temperature: float = 0.1,
    timeout: int = 25,
    model_name: str | None = None,
    max_calls: int = 4,
    request_id: str = "",
    raise_on_error: bool = False,
) -> tuple[list[dict[str, Any]], str | None]:
    """Call Gemini with AUTO function calling via ``google-genai`` SDK.

    Returns ``(tool_plan, error_or_none)``.
    """
    if not available():
        STATS["skipped"] += 1
        return [], "gemini_unavailable"
    if not tools:
        return [], "no_tools"
    STATS["calls"] += 1
    key = _api_key()
    model = (model_name or "").strip() or router_model()
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(timeout=timeout * 1000),
        )
    except Exception as exc:
        _note_failure(exc, request_id=request_id)
        if raise_on_error:
            raise LLMUnavailableError("Gemini client could not be initialized") from exc
        return [], "client_unavailable"
    cfg = types.GenerateContentConfig(
        tools=tools,
        tool_config=types.ToolConfig(
            function_calling_config=types.FunctionCallingConfig(mode="AUTO")
        ),
        temperature=temperature,
        system_instruction=system,
        thinking_config=types.ThinkingConfig(thinking_budget=0),
    )

    def _call(target_model: str) -> list[dict[str, Any]]:
        resp = client.models.generate_content(model=target_model, contents=prompt, config=cfg)
        plan: list[dict[str, Any]] = []
        fcs = getattr(resp, "function_calls", None) or []
        if not fcs:
            cands = getattr(resp, "candidates", None) or []
            if cands:
                parts = getattr(getattr(cands[0], "content", None), "parts", None) or []
                for p in parts:
                    fc = getattr(p, "function_call", None)
                    if fc:
                        fcs.append(fc)
        for fc in fcs[:max_calls]:
            name = getattr(fc, "name", None) or ""
            if not name:
                continue
            raw_args = getattr(fc, "args", None) or {}
            try:
                args = dict(raw_args)
            except Exception:
                args = {}
            plan.append({"name": name, "args": args})
        return plan

    ok, value, err = _invoke_with_resilience(
        _call,
        primary_model=model,
        request_id=request_id,
        raise_on_error=raise_on_error,
    )
    if ok:
        return value, None
    return [], f"{type(err).__name__}: {str(err)[:160]}" if err else "llm_failed"


def embed_texts(
    texts: list[str],
    *,
    task_type: str = "RETRIEVAL_DOCUMENT",
    dims: int = 768,
) -> list[list[float]]:
    if not available() or not texts:
        return [[] for _ in texts]
    key = _api_key()
    model = _embed_model_name()
    out: list[list[float]] = []
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=key)
        for text in texts:
            try:
                res = client.models.embed_content(
                    model=model,
                    contents=(text or "")[:6000],
                    config=types.EmbedContentConfig(
                        task_type=task_type,
                        output_dimensionality=dims,
                    ),
                )
                embs = getattr(res, "embeddings", None) or []
                vec = list(getattr(embs[0], "values", []) or []) if embs else []
                out.append(vec)
            except Exception as exc:  # noqa: BLE001
                logger.warning("embed_content failed: %s", str(exc)[:160])
                out.append([])
        return out
    except Exception as exc:  # noqa: BLE001
        _note_failure(exc)
        return [[] for _ in texts]


def embed_query(text: str, *, dims: int = 768) -> list[float]:
    if not (text or "").strip():
        return []
    res = embed_texts([text], task_type="RETRIEVAL_QUERY", dims=dims)
    return res[0] if res else []
