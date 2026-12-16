"""Web Push / PWA channel adapter with signed one-time notification action tokens."""

from __future__ import annotations

from typing import Any

from django.core import signing

from api.niva.services.channels.base import OutboundMessage, render_for

_SALT = "niva.push.action.v1"


def sign_action_token(user_id: int, nudge_id: int, action: str) -> str:
    return signing.dumps({"u": user_id, "n": nudge_id, "a": action}, salt=_SALT)


def verify_action_token(token: str, *, max_age: int = 86400) -> dict[str, Any] | None:
    try:
        data = signing.loads(token, salt=_SALT, max_age=max_age)
        return data if isinstance(data, dict) else None
    except Exception:
        return None


class PushChannel:
    id = "push"
    capabilities = {"text", "buttons"}

    def send(self, user, message: OutboundMessage) -> dict[str, Any]:
        from api.models import ChannelIdentity

        ident = ChannelIdentity.objects.filter(user=user, channel=self.id, is_active=True).first()
        if not ident:
            return {"ok": False, "error": "no_push_subscription"}
        body = "Open Niva for details." if message.sensitive else render_for(message.text, self.id)
        return {"ok": True, "endpoint": ident.external_id, "body": body[:200]}
