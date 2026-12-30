"""Deliver proactive messages to linked channels (Telegram) under quiet hours and a daily cap."""

from __future__ import annotations

import os
from datetime import time as dtime
from typing import Any

from django.utils import timezone

DEFAULT_QUIET = (dtime(22, 30), dtime(7, 0))


def _daily_cap() -> int:
    try:
        return max(1, int(os.getenv("NIVA_PROACTIVE_DAILY_CAP", "3")))
    except ValueError:
        return 3


def channel_quiet_now(settings_obj, now=None) -> bool:
    """User quiet hours, or 22:30–07:00 when the user never set any."""
    now = now or timezone.localtime()
    start = getattr(settings_obj, "quiet_hours_start", None) or DEFAULT_QUIET[0]
    end = getattr(settings_obj, "quiet_hours_end", None) or DEFAULT_QUIET[1]
    t = now.time()
    if start <= end:
        return start <= t <= end
    return t >= start or t <= end


def push_to_channels(
    user, text: str, *, kind: str, sensitive: bool = False, dedupe_key: str = "", now=None
) -> dict[str, Any]:
    from api.models import ChannelIdentity, NivaCompanionSettings
    from api.niva.flags import flag, safe_mode
    from api.niva.services.channels.base import OutboundMessage
    from api.niva.services.channels.telegram import TelegramChannel

    if not text or safe_mode() or not (flag("NIVA_TELEGRAM") or flag("NIVA_CHANNELS")):
        return {"sent": False, "reason": "disabled"}
    ident = ChannelIdentity.objects.filter(user=user, channel="telegram", is_active=True).first()
    if not ident:
        return {"sent": False, "reason": "not_linked"}
    s = NivaCompanionSettings.objects.filter(user=user).first()
    if s is not None and not s.proactive_enabled:
        return {"sent": False, "reason": "paused"}
    now = now or timezone.localtime()
    if channel_quiet_now(s, now):
        return {"sent": False, "reason": "quiet_hours"}
    meta = dict(ident.metadata or {})
    today = now.date().isoformat()
    count = int(meta.get("push_count") or 0) if meta.get("push_day") == today else 0
    if count >= _daily_cap():
        return {"sent": False, "reason": "daily_cap"}
    if dedupe_key:
        from api.niva.services.queue import claim_once

        if dedupe_key in (meta.get("push_keys") or []) or not claim_once(
            f"push:{user.id}:{dedupe_key}", ttl=86400 * 2
        ):
            return {"sent": False, "reason": "duplicate"}
    res = TelegramChannel().send(user, OutboundMessage(text=text, sensitive=sensitive))
    ident.refresh_from_db(fields=["metadata"])
    meta = dict(ident.metadata or {})
    meta["push_day"] = today
    meta["push_count"] = count + 1
    if dedupe_key:
        meta["push_keys"] = ((meta.get("push_keys") or []) + [dedupe_key])[-50:]
    meta.setdefault("push_log", [])
    meta["push_log"] = (meta["push_log"] + [{"at": now.isoformat(), "kind": kind, "ok": bool(res.get("ok"))}])[-20:]
    ident.metadata = meta
    ident.save(update_fields=["metadata"])
    return {"sent": bool(res.get("ok")), "reason": "ok" if res.get("ok") else "send_failed"}
