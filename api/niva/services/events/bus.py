"""Internal Niva event bus (pub/sub + NivaEvent persistence)."""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import timedelta
from typing import Any, Callable

from django.utils import timezone

logger = logging.getLogger("niva.events")

Handler = Callable[[int, dict[str, Any]], Any]
_HANDLERS: dict[str, list[Handler]] = defaultdict(list)


def subscribe(event_type: str):
    """Decorator to register an in-process or queued handler for ``event_type``."""

    def deco(fn: Handler) -> Handler:
        if fn not in _HANDLERS[event_type]:
            _HANDLERS[event_type].append(fn)
        return fn

    return deco


def registered_handlers(event_type: str) -> list[Handler]:
    return list(_HANDLERS.get(event_type, []))


def publish(
    event_type: str,
    user_id: int | None,
    payload: dict[str, Any] | None = None,
    *,
    dispatch_async: bool = True,
):
    """Persist a ``NivaEvent`` and invoke subscribed handlers."""
    if not user_id:
        return None
    from api.models import NivaEvent

    ev = NivaEvent.objects.create(
        user_id=user_id,
        type=event_type[:64],
        payload=dict(payload or {}),
        processed=False,
    )
    handlers = list(_HANDLERS.get(event_type, [])) + list(_HANDLERS.get("*", []))
    if not handlers:
        ev.processed = True
        ev.save(update_fields=["processed"])
        return ev

    for handler in handlers:
        try:
            if dispatch_async:
                from api.niva.flags import flag

                if flag("NIVA_QUEUE"):
                    from api.niva.tasks import run_event_handler_task

                    if run_event_handler_task is not None:
                        try:
                            run_event_handler_task.apply_async(
                                args=[
                                    f"{handler.__module__}.{handler.__name__}",
                                    user_id,
                                    event_type,
                                    dict(payload or {}),
                                ],
                                queue="default",
                            )
                            continue
                        except Exception:
                            pass
            handler(user_id, dict(payload or {}))
        except Exception as exc:
            logger.warning("Event handler %s failed for %s: %s", handler.__name__, event_type, exc)
    ev.processed = True
    ev.save(update_fields=["processed"])
    return ev


def purge_old_events(*, days: int = 90) -> int:
    """Retain events for ``days`` days (default 90), then purge."""
    from api.models import NivaEvent

    cutoff = timezone.now() - timedelta(days=days)
    deleted, _ = NivaEvent.objects.filter(created_at__lt=cutoff).delete()
    return deleted
