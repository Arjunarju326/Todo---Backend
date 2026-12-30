"""Channel abstraction, one-time-code linking, and channel-aware formatting."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from django.utils import timezone


@dataclass
class InboundMessage:
    channel: str
    external_id: str
    text: str
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class OutboundMessage:
    text: str
    actions: list[dict[str, str]] = field(default_factory=list)
    sensitive: bool = False
    silent: bool = False


class Channel(Protocol):
    id: str
    capabilities: set[str]

    def verify_incoming(self, request) -> bool: ...
    def parse_incoming(self, request) -> InboundMessage | None: ...
    def send(self, user, message: OutboundMessage) -> dict[str, Any]: ...


_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
_MAX_LINK_ATTEMPTS_PER_HOUR = 5


def _code_ttl_seconds() -> int:
    try:
        return max(60, int(os.getenv("NIVA_LINK_CODE_TTL_SECONDS", "600")))
    except ValueError:
        return 600


def _hash_code(code: str) -> str:
    return hashlib.sha256((code or "").strip().upper().encode("utf-8")).hexdigest()


def create_linking_code(user, channel: str) -> str:
    """Create a single-use, short-lived linking code; only its hash is stored."""
    from api.models import NivaPendingAction

    NivaPendingAction.objects.filter(user=user, kind="channel_link", payload__channel=channel).delete()
    code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
    NivaPendingAction.objects.create(
        user=user,
        kind="channel_link",
        payload={
            "channel": channel,
            "code_hash": _hash_code(code),
            "expires_at": (timezone.now() + timedelta(seconds=_code_ttl_seconds())).isoformat(),
        },
    )
    return code


def _too_many_attempts(channel: str, external_id: str) -> bool:
    from django.core.cache import cache

    key = f"niva:linkfail:{channel}:{external_id}"
    return int(cache.get(key) or 0) >= _MAX_LINK_ATTEMPTS_PER_HOUR


def _record_failed_attempt(channel: str, external_id: str) -> None:
    from django.core.cache import cache

    key = f"niva:linkfail:{channel}:{external_id}"
    if not cache.add(key, 1, 3600):
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, 1, 3600)


def verify_linking_code(channel: str, external_id: str, code: str):
    """Link ``(channel, external_id)`` to the user who generated ``code``."""
    from api.models import ChannelIdentity, NivaPendingAction

    external_id = str(external_id)[:160]
    if _too_many_attempts(channel, external_id):
        return None
    wanted = _hash_code(code)
    pa = (
        NivaPendingAction.objects.filter(kind="channel_link", payload__channel=channel, payload__code_hash=wanted)
        .select_related("user")
        .first()
    )
    if pa is None:
        _record_failed_attempt(channel, external_id)
        return None
    expires = (pa.payload or {}).get("expires_at")
    try:
        expired = expires and datetime.fromisoformat(expires) < timezone.now()
    except ValueError:
        expired = True
    if expired:
        pa.delete()
        _record_failed_attempt(channel, external_id)
        return None
    ChannelIdentity.objects.filter(user=pa.user, channel=channel).exclude(external_id=external_id).update(
        is_active=False
    )
    ident, _ = ChannelIdentity.objects.update_or_create(
        channel=channel,
        external_id=external_id,
        defaults={"user": pa.user, "is_active": True, "verified_at": timezone.now(), "metadata": {}},
    )
    pa.delete()
    return ident.user


def unlink_channel(user, channel: str) -> int:
    from api.models import ChannelIdentity

    return ChannelIdentity.objects.filter(user=user, channel=channel, is_active=True).update(is_active=False)


def channel_status(user, channel: str) -> dict[str, Any]:
    from api.models import ChannelIdentity

    ident = ChannelIdentity.objects.filter(user=user, channel=channel, is_active=True).first()
    if not ident:
        return {"linked": False}
    meta = ident.metadata or {}
    return {
        "linked": True,
        "displayHint": ident.display_hint,
        "linkedAt": ident.verified_at.isoformat() if ident.verified_at else None,
        "lastDeliveryOk": meta.get("last_delivery_ok"),
        "lastDeliveryError": meta.get("last_delivery_error") or "",
    }


def resolve_channel_user(channel: str, external_id: str):
    from api.models import ChannelIdentity

    ident = ChannelIdentity.objects.filter(
        channel=channel, external_id=str(external_id), is_active=True, verified_at__isnull=False
    ).select_related("user").first()
    return ident.user if ident else None


def render_for(reply: str, channel: str) -> str:
    """Format Niva's reply safely for ``web``, ``telegram``, ``whatsapp``, ``push``, or ``voice``."""
    text = (reply or "").strip()
    if channel == "voice":
        from api.niva.services.tts import to_spoken

        return to_spoken(text)[:450]
    if channel in ("telegram", "whatsapp"):
        return text[:3500]
    return text
