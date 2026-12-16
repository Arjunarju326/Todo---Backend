"""Channel abstraction, one-time-code linking, and channel-aware formatting."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, field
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


class Channel(Protocol):
    id: str
    capabilities: set[str]

    def verify_incoming(self, request) -> bool: ...
    def parse_incoming(self, request) -> InboundMessage | None: ...
    def send(self, user, message: OutboundMessage) -> dict[str, Any]: ...


def create_linking_code(user, channel: str) -> str:
    """Create a 6-character one-time linking code stored in ``NivaPendingAction``."""
    from api.models import NivaPendingAction

    code = secrets.token_hex(3).upper()
    NivaPendingAction.objects.create(
        user=user,
        kind="channel_link",
        payload={"channel": channel, "code": code},
    )
    return code


def verify_linking_code(channel: str, external_id: str, code: str):
    """Link ``(channel, external_id)`` to the user who generated ``code``."""
    from api.models import ChannelIdentity, NivaPendingAction

    clean_code = (code or "").strip().upper()
    for pa in NivaPendingAction.objects.filter(kind="channel_link").order_by("-created_at")[:50]:
        payload = pa.payload or {}
        if payload.get("channel") == channel and payload.get("code") == clean_code:
            ident, _ = ChannelIdentity.objects.update_or_create(
                channel=channel,
                external_id=str(external_id)[:160],
                defaults={"user": pa.user, "is_active": True, "verified_at": timezone.now()},
            )
            pa.delete()
            return ident.user
    return None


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
        text = re.sub(r"https?://\S+", "", text)
        text = re.sub(r"[*_`#>•]+", " ", text)
        text = re.sub(r"\s+", " ", text).strip()
        return text[:450]
    if channel in ("telegram", "whatsapp"):
        return text[:3500]
    return text
