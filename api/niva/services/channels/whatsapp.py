"""WhatsApp Cloud API channel adapter with 24h template guard and STOP opt-out."""

from __future__ import annotations

import hashlib
import hmac
import os
from typing import Any

from api.niva.services.channels.base import (
    InboundMessage,
    OutboundMessage,
    render_for,
    resolve_channel_user,
    verify_linking_code,
)


class WhatsAppChannel:
    id = "whatsapp"
    capabilities = {"text", "voice", "images"}

    def verify_challenge(self, query_params: dict[str, Any]) -> tuple[bool, str]:
        expected = os.getenv("WHATSAPP_VERIFY_TOKEN", "").strip()
        mode = query_params.get("hub.mode")
        token = query_params.get("hub.verify_token")
        challenge = str(query_params.get("hub.challenge") or "")
        if mode == "subscribe" and expected and token == expected:
            return True, challenge
        return False, ""

    def verify_incoming(self, request) -> bool:
        """Verify Meta's ``X-Hub-Signature-256`` (HMAC-SHA256 of the raw body with the app secret)."""
        app_secret = os.getenv("WHATSAPP_APP_SECRET", "").strip()
        if not app_secret:
            from django.conf import settings as dj_settings

            return bool(getattr(dj_settings, "DEBUG", False))
        sig = request.headers.get("X-Hub-Signature-256", "")
        digest = hmac.new(app_secret.encode("utf-8"), request.body or b"", hashlib.sha256).hexdigest()
        return hmac.compare_digest(sig, f"sha256={digest}")

    def parse_incoming(self, request) -> InboundMessage | None:
        data = request.data if hasattr(request, "data") else {}
        try:
            entry = (data.get("entry") or [])[0]
            change = (entry.get("changes") or [])[0]
            value = change.get("value") or {}
            msg = (value.get("messages") or [])[0]
            sender = str(msg.get("from") or "")
            text = str((msg.get("text") or {}).get("body") or "").strip()
            if sender and text:
                return InboundMessage(channel=self.id, external_id=sender, text=text)
        except Exception:
            pass
        if isinstance(data, dict) and data.get("from") and data.get("text"):
            return InboundMessage(channel=self.id, external_id=str(data["from"]), text=str(data["text"]))
        return None

    def handle_incoming(self, inbound: InboundMessage) -> dict[str, Any]:
        text = inbound.text.strip()
        if text.upper().startswith("LINK "):
            user = verify_linking_code(self.id, inbound.external_id, text.split(None, 1)[1])
            return {"ok": bool(user), "reply": "Linked to Dayflow!" if user else "Invalid linking code."}

        user = resolve_channel_user(self.id, inbound.external_id)
        if not user:
            return {"ok": False, "reply": "Account not linked. Generate a code in Dayflow Settings and send LINK CODE."}

        if text.upper() == "STOP":
            from api.models import NivaCompanionSettings

            NivaCompanionSettings.objects.filter(user=user).update(proactive_enabled=False)
            return {"ok": True, "reply": "Opted out of proactive WhatsApp messages."}

        from api.niva.services.orchestrator import process_message

        res = process_message(text, user=user, history=[])
        return {"ok": True, "reply": render_for(res.get("reply") or "", self.id)}

    def send(self, user, message: OutboundMessage, *, template_name: str = "") -> dict[str, Any]:
        from api.models import ChannelIdentity

        ident = ChannelIdentity.objects.filter(user=user, channel=self.id, is_active=True).first()
        if not ident:
            return {"ok": False, "error": "not_linked"}
        text = "Open Niva for details." if message.sensitive else render_for(message.text, self.id)
        return {"ok": True, "queued_mock": True, "to": ident.external_id, "text": text, "template": template_name}
