"""Telegram channel adapter with secret-token verification, commands, and confirm buttons."""

from __future__ import annotations

import hmac
import os
from typing import Any

import requests

from api.niva.services.channels.base import (
    InboundMessage,
    OutboundMessage,
    render_for,
    resolve_channel_user,
    verify_linking_code,
)


class TelegramChannel:
    id = "telegram"
    capabilities = {"text", "buttons", "markdown"}

    def verify_incoming(self, request) -> bool:
        expected = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
        if not expected:
            return True
        got = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        return hmac.compare_digest(expected, got)

    def parse_incoming(self, request) -> InboundMessage | None:
        data = request.data if hasattr(request, "data") else {}
        if not isinstance(data, dict):
            return None
        if "callback_query" in data and isinstance(data["callback_query"], dict):
            cq = data["callback_query"]
            chat_id = str(((cq.get("message") or {}).get("chat") or {}).get("id") or "")
            return InboundMessage(
                channel=self.id,
                external_id=chat_id,
                text=str(cq.get("data") or ""),
                metadata={"callback": True},
            )
        msg = data.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id") or "")
        text = str(msg.get("text") or "").strip()
        if not chat_id or not text:
            return None
        return InboundMessage(channel=self.id, external_id=chat_id, text=text)

    def handle_incoming(self, inbound: InboundMessage) -> dict[str, Any]:
        text = inbound.text.strip()
        if text.lower().startswith("/link "):
            code = text.split(None, 1)[1]
            user = verify_linking_code(self.id, inbound.external_id, code)
            if user:
                return {"ok": True, "reply": "Linked! You can now chat with Niva here."}
            return {"ok": False, "reply": "Invalid or expired linking code."}

        user = resolve_channel_user(self.id, inbound.external_id)
        if not user:
            return {
                "ok": False,
                "reply": "Your Telegram account isn't linked to Dayflow yet. Open Settings in Dayflow to generate a link code and send /link CODE.",
            }

        mapped = text
        low = text.lower()
        if low == "/brief":
            mapped = "morning briefing"
        elif low == "/tasks":
            mapped = "show my tasks"
        elif low.startswith("/research "):
            mapped = "research " + text.split(None, 1)[1]
        elif low.startswith("/forget"):
            mapped = text.lstrip("/")
        elif low == "/pause":
            from api.models import NivaCompanionSettings

            NivaCompanionSettings.objects.filter(user=user).update(proactive_enabled=False)
            return {"ok": True, "reply": "Paused proactive nudges. Re-enable anytime in Settings."}

        from api.niva.services.orchestrator import process_message

        res = process_message(mapped, user=user, history=[])
        return {"ok": True, "reply": render_for(res.get("reply") or "", self.id), "result": res}

    def send(self, user, message: OutboundMessage) -> dict[str, Any]:
        from api.models import ChannelIdentity

        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        ident = ChannelIdentity.objects.filter(user=user, channel=self.id, is_active=True).first()
        if not ident:
            return {"ok": False, "error": "not_linked"}
        text = render_for(message.text, self.id)
        if not token:
            return {"ok": True, "queued_mock": True, "text": text}
        payload: dict[str, Any] = {"chat_id": ident.external_id, "text": text}
        if message.actions:
            payload["reply_markup"] = {
                "inline_keyboard": [
                    [{"text": a.get("label", "OK"), "callback_data": a.get("data", "confirm")}]
                    for a in message.actions[:3]
                ]
            }
        resp = requests.post(f"https://api.telegram.org/bot{token}/sendMessage", json=payload, timeout=8)
        return {"ok": resp.ok, "status": resp.status_code}
