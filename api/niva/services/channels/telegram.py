"""Telegram channel: verified webhook, account linking, commands, confirm buttons, voice replies."""

from __future__ import annotations

import hashlib
import hmac
import html
import logging
import os
import re
import secrets
import time
from typing import Any

import requests
from django.conf import settings as dj_settings
from django.utils import timezone

from api.niva.services.channels.base import (
    InboundMessage,
    OutboundMessage,
    channel_status,
    render_for,
    resolve_channel_user,
    unlink_channel,
    verify_linking_code,
)

logger = logging.getLogger("niva.telegram")

MAX_PART = 3500
HISTORY_TURNS = 12
CONFIRM_TTL_SECONDS = 15 * 60

HELP_TEXT = (
    "I'm Niva. Commands:\n"
    "/tasks – pending and overdue tasks\n"
    "/brief – today's briefing\n"
    "/loops – open loops I'm tracking\n"
    "/research <topic> – research something\n"
    "/forget <topic> – forget a memory\n"
    "/audio on | off – voice replies\n"
    "/pause – stop proactive messages, /resume – start again\n"
    "/unlink – disconnect this chat\n"
    "Or just type what you need."
)
UNLINKED_TEXT = (
    "Hi, I'm Niva. I only chat with linked Dayflow accounts.\n"
    "To link: open Dayflow → Niva → Telegram, get a code, then send /link CODE here."
)


def _token() -> str:
    return os.getenv("TELEGRAM_BOT_TOKEN", "").strip()


def _callback_secret() -> bytes:
    raw = os.getenv("CALLBACK_HMAC_SECRET", "").strip() or getattr(dj_settings, "SECRET_KEY", "")
    return raw.encode("utf-8")


def _sign(chat_id: str, nonce: str, choice: str) -> str:
    msg = f"{chat_id}:{nonce}:{choice}".encode("utf-8")
    return hmac.new(_callback_secret(), msg, hashlib.sha256).hexdigest()[:10]


# ---------------------------------------------------------------- formatting


def _split(text: str, limit: int = MAX_PART) -> list[str]:
    text = (text or "").strip()
    if len(text) <= limit:
        return [text] if text else []
    parts: list[str] = []
    buf = ""
    for para in re.split(r"(\n\s*\n)", text):
        if len(buf) + len(para) <= limit:
            buf += para
            continue
        if buf.strip():
            parts.append(buf.strip())
        buf = ""
        while len(para) > limit:
            cut = para.rfind(". ", 0, limit)
            cut = cut + 1 if cut > limit // 2 else limit
            parts.append(para[:cut].strip())
            para = para[cut:]
        buf = para
    if buf.strip():
        parts.append(buf.strip())
    return parts


def to_telegram_html(text: str) -> str:
    out = html.escape(text or "", quote=False)
    out = re.sub(r"```(?:[\w+-]+)?\n?(.*?)```", lambda m: f"<pre>{m.group(1).strip()}</pre>", out, flags=re.S)
    out = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", out)
    out = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", out)
    out = re.sub(r"(?m)^#{1,6}\s*(.+)$", r"<b>\1</b>", out)
    out = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r'<a href="\2">\1</a>', out)
    out = re.sub(r"(?m)^\s*[-*]\s+", "• ", out)
    return out


def _plain(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text or "")
    text = re.sub(r"`{1,3}", "", text)
    return re.sub(r"(?m)^#{1,6}\s*", "", text)


# ---------------------------------------------------------------- Bot API


def bot_api(
    method: str, payload: dict[str, Any] | None = None, *, files=None, retries: int = 3, timeout: int = 15
) -> dict[str, Any]:
    token = _token()
    if not token:
        return {"ok": False, "mock": True, "method": method, "payload": payload}
    url = f"https://api.telegram.org/bot{token}/{method}"
    for attempt in range(retries):
        try:
            if files:
                resp = requests.post(url, data=payload, files=files, timeout=20)
            else:
                resp = requests.post(url, json=payload, timeout=timeout)
        except requests.RequestException as exc:
            if attempt + 1 >= retries:
                return {"ok": False, "error": type(exc).__name__}
            time.sleep(1.5 * (attempt + 1))
            continue
        try:
            data = resp.json()
        except ValueError:
            data = {"ok": False, "description": resp.text[:200]}
        if resp.status_code == 429:
            wait = int(((data.get("parameters") or {}).get("retry_after")) or 2)
            time.sleep(min(wait, 10))
            continue
        if resp.status_code >= 500 and attempt + 1 < retries:
            time.sleep(1.5 * (attempt + 1))
            continue
        data["http_status"] = resp.status_code
        return data
    return {"ok": False, "error": "retries_exhausted"}


def _record_delivery(chat_id: str, res: dict[str, Any]) -> None:
    from api.models import ChannelIdentity

    ident = ChannelIdentity.objects.filter(channel="telegram", external_id=str(chat_id), is_active=True).first()
    if not ident:
        return
    meta = dict(ident.metadata or {})
    if res.get("ok") or res.get("mock"):
        meta["last_delivery_ok"] = timezone.now().isoformat()
        meta["last_delivery_error"] = ""
    else:
        meta["last_delivery_error"] = str(res.get("description") or res.get("error") or "failed")[:200]
        if res.get("http_status") == 403:
            ident.is_active = False
    ident.metadata = meta
    ident.save(update_fields=["metadata", "is_active"])


def send_text(chat_id: str, text: str, *, buttons: list[dict[str, str]] | None = None, silent: bool = False) -> list[dict]:
    """Send ``text`` as HTML parts (plain-text fallback on parse errors). Buttons go on the last part."""
    results: list[dict] = []
    parts = _split(text)
    for i, part in enumerate(parts):
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": to_telegram_html(part),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
            "disable_notification": silent,
        }
        if buttons and i == len(parts) - 1:
            payload["reply_markup"] = {"inline_keyboard": [[{"text": b["label"], "callback_data": b["data"]} for b in buttons]]}
        res = bot_api("sendMessage", payload)
        if not res.get("ok") and res.get("http_status") == 400:
            payload.pop("parse_mode", None)
            payload["text"] = _plain(part)
            res = bot_api("sendMessage", payload)
        results.append(res)
        _record_delivery(chat_id, res)
        if res.get("http_status") == 403:
            break
        if i < len(parts) - 1:
            time.sleep(1.0)
    return results


def send_voice(chat_id: str, audio: bytes, *, caption: str = "") -> dict:
    payload = {"chat_id": chat_id}
    if caption:
        payload["caption"] = caption[:900]
    res = bot_api("sendVoice", payload, files={"voice": ("niva.ogg", audio, "audio/ogg")})
    _record_delivery(chat_id, res)
    return res


# ---------------------------------------------------------------- channel


class TelegramChannel:
    id = "telegram"
    capabilities = {"text", "buttons", "markdown", "voice"}

    # ---- webhook auth
    def verify_incoming(self, request) -> bool:
        expected = os.getenv("TELEGRAM_WEBHOOK_SECRET", "").strip()
        if not expected:
            return bool(getattr(dj_settings, "DEBUG", False)) and not _token()
        got = request.headers.get("X-Telegram-Bot-Api-Secret-Token", "")
        return hmac.compare_digest(expected, got)

    def parse_incoming(self, request) -> InboundMessage | None:
        data = request.data if hasattr(request, "data") else {}
        return self.parse_update(data if isinstance(data, dict) else {})

    def parse_update(self, data: dict[str, Any]) -> InboundMessage | None:
        if isinstance(data.get("callback_query"), dict):
            cq = data["callback_query"]
            chat = (cq.get("message") or {}).get("chat") or {}
            return InboundMessage(
                channel=self.id,
                external_id=str(chat.get("id") or ""),
                text=str(cq.get("data") or ""),
                metadata={
                    "callback": True,
                    "callback_id": cq.get("id"),
                    "from_id": str((cq.get("from") or {}).get("id") or ""),
                    "message_id": (cq.get("message") or {}).get("message_id"),
                },
            )
        msg = data.get("message") or {}
        chat = msg.get("chat") or {}
        if not chat.get("id"):
            return None
        return InboundMessage(
            channel=self.id,
            external_id=str(chat["id"]),
            text=str(msg.get("text") or "").strip(),
            metadata={
                "chat_type": chat.get("type") or "private",
                "username": (msg.get("from") or {}).get("username") or "",
                "non_text": not msg.get("text"),
            },
        )

    # ---- update processing (sends replies itself)
    def process_update(self, update: dict[str, Any]) -> dict[str, Any]:
        inbound = self.parse_update(update)
        if inbound is None or not inbound.external_id:
            return {"ok": True, "ignored": True}
        chat_id = inbound.external_id
        if inbound.metadata.get("callback"):
            return self._handle_callback(inbound)
        if inbound.metadata.get("chat_type") != "private":
            return {"ok": True, "ignored": "group"}
        if inbound.metadata.get("non_text"):
            send_text(chat_id, "I can only read text messages for now.")
            return {"ok": True, "ignored": "non_text"}

        bot_api("sendChatAction", {"chat_id": chat_id, "action": "typing"})
        out = self.handle_incoming(inbound)
        if out.get("silent"):
            return out
        user = out.get("user")
        send_text(chat_id, out.get("reply") or "", buttons=out.get("buttons"))
        if user is not None and out.get("speak"):
            self._maybe_send_voice(user, chat_id, out.get("reply") or "")
        return {k: v for k, v in out.items() if k != "user"}

    def handle_incoming(self, inbound: InboundMessage) -> dict[str, Any]:
        text = (inbound.text or "").strip()
        low = text.lower()
        chat_id = inbound.external_id

        code = ""
        if low.startswith("/link"):
            code = text.split(None, 1)[1] if len(text.split()) > 1 else ""
        elif low.startswith("/start") and len(text.split()) > 1:
            code = text.split(None, 1)[1]
        if code:
            user = verify_linking_code(self.id, chat_id, code)
            if not user:
                return {"ok": False, "reply": "That code is invalid or expired. Generate a new one in Dayflow."}
            hint = inbound.metadata.get("username") or ""
            if hint:
                from api.models import ChannelIdentity

                ChannelIdentity.objects.filter(channel=self.id, external_id=chat_id).update(display_hint=f"@{hint}"[:120])
            name = (user.first_name or user.username or "you").strip()
            return {"ok": True, "reply": f"Linked to {name}. Try /tasks or just ask me anything."}

        if low in ("/help", "/start"):
            user = resolve_channel_user(self.id, chat_id)
            return {"ok": True, "reply": HELP_TEXT if user else UNLINKED_TEXT}

        user = resolve_channel_user(self.id, chat_id)
        if not user:
            from api.niva.services.queue import claim_once

            if not claim_once(f"tg:unlinked:{chat_id}", ttl=600):
                return {"ok": False, "silent": True, "reply": ""}
            return {"ok": False, "reply": UNLINKED_TEXT}

        cmd = self._command(user, chat_id, text, low)
        if cmd is not None:
            return {**cmd, "user": user}

        mapped = text
        if low == "/brief":
            mapped = "morning briefing"
        elif low == "/tasks":
            mapped = "show my tasks"
        elif low.startswith("/research"):
            topic = text.split(None, 1)[1] if len(text.split()) > 1 else ""
            if not topic:
                return {"ok": False, "reply": "Send /research followed by a topic.", "user": user}
            send_text(chat_id, f"Researching “{topic[:80]}”… I'll reply here when it's ready.")
            mapped = "research " + topic
        elif low.startswith("/forget"):
            mapped = text.lstrip("/")
        return {**self._chat(user, chat_id, mapped), "user": user}

    def _command(self, user, chat_id: str, text: str, low: str) -> dict[str, Any] | None:
        from api.models import NivaCompanionSettings

        if low == "/pause":
            NivaCompanionSettings.objects.update_or_create(user=user, defaults={"proactive_enabled": False})
            return {"ok": True, "reply": "Paused proactive messages. Chat still works. Send /resume to restart."}
        if low == "/resume":
            NivaCompanionSettings.objects.update_or_create(user=user, defaults={"proactive_enabled": True})
            return {"ok": True, "reply": "Proactive messages are back on (quiet hours still apply)."}
        if low == "/unlink":
            unlink_channel(user, self.id)
            return {"ok": True, "reply": "This chat is unlinked. Link again from Dayflow anytime."}
        if low.startswith("/audio"):
            arg = low.split()[1] if len(low.split()) > 1 else ""
            s, _ = NivaCompanionSettings.objects.get_or_create(user=user)
            if arg in ("on", "off"):
                s.audio_reply_telegram = arg == "on"
                s.save(update_fields=["audio_reply_telegram", "updated_at"])
            state = "on" if s.audio_reply_telegram else "off"
            return {"ok": True, "reply": f"Voice replies are {state}. Use /audio on or /audio off."}
        if low == "/loops":
            from api.models import NivaOpenLoop

            loops = list(NivaOpenLoop.objects.filter(user=user, status="open").order_by("-created_at")[:8])
            if not loops:
                return {"ok": True, "reply": "No open loops right now."}
            lines = "\n".join(f"• {l.text[:140]}" for l in loops)
            return {"ok": True, "reply": f"Open loops:\n{lines}"}
        return None

    def _chat(self, user, chat_id: str, message: str) -> dict[str, Any]:
        from api.models import ChannelIdentity, NivaCompanionSettings
        from api.niva.flags import user_flag
        from api.niva.services.orchestrator import process_message

        ident = ChannelIdentity.objects.filter(channel=self.id, external_id=chat_id, is_active=True).first()
        meta = dict((ident.metadata if ident else None) or {})
        history = list(meta.get("history") or [])[-HISTORY_TURNS:]
        res = process_message(message, user=user, history=history + [{"role": "user", "content": message}])
        reply = render_for(str(res.get("reply") or res.get("response") or ""), self.id) or "Done."

        buttons = None
        if res.get("response_type") == "permission_confirmation":
            nonce = secrets.token_hex(4)
            meta["confirm"] = {"nonce": nonce, "exp": time.time() + CONFIRM_TTL_SECONDS}
            buttons = [
                {"label": "Yes", "data": f"cf:{nonce}:y:{_sign(chat_id, nonce, 'y')}"},
                {"label": "Cancel", "data": f"cf:{nonce}:n:{_sign(chat_id, nonce, 'n')}"},
            ]
        if ident:
            meta["history"] = (history + [{"role": "user", "content": message[:1000]}, {"role": "assistant", "content": reply[:1500]}])[-HISTORY_TURNS:]
            ident.metadata = meta
            ident.save(update_fields=["metadata"])

        s = NivaCompanionSettings.objects.filter(user=user).first()
        speak = bool(s and s.audio_reply_telegram and user_flag(user, "NIVA_AUDIO_REPLIES") and not buttons)
        return {"ok": True, "reply": reply, "buttons": buttons, "speak": speak, "result": res}

    def _handle_callback(self, inbound: InboundMessage) -> dict[str, Any]:
        from api.models import ChannelIdentity

        chat_id = inbound.external_id
        meta_in = inbound.metadata
        bot_api("answerCallbackQuery", {"callback_query_id": meta_in.get("callback_id")})
        if meta_in.get("from_id") and meta_in["from_id"] != chat_id:
            return {"ok": False, "reason": "wrong_user"}
        m = re.fullmatch(r"cf:([0-9a-f]{8}):([yn]):([0-9a-f]{10})", inbound.text or "")
        if not m or not hmac.compare_digest(_sign(chat_id, m.group(1), m.group(2)), m.group(3)):
            return {"ok": False, "reason": "bad_signature"}
        user = resolve_channel_user(self.id, chat_id)
        ident = ChannelIdentity.objects.filter(channel=self.id, external_id=chat_id, is_active=True).first()
        if not user or not ident:
            return {"ok": False, "reason": "unlinked"}
        meta = dict(ident.metadata or {})
        pending = meta.get("confirm") or {}
        if pending.get("nonce") != m.group(1):
            send_text(chat_id, "That request was already handled.")
            return {"ok": False, "reason": "already_handled"}
        meta.pop("confirm", None)
        ident.metadata = meta
        ident.save(update_fields=["metadata"])
        if meta_in.get("message_id"):
            bot_api("editMessageReplyMarkup", {"chat_id": chat_id, "message_id": meta_in["message_id"], "reply_markup": {"inline_keyboard": []}})
        if float(pending.get("exp") or 0) < time.time():
            send_text(chat_id, "That confirmation expired. Ask me again.")
            return {"ok": False, "reason": "expired"}
        out = self._chat(user, chat_id, "yes" if m.group(2) == "y" else "cancel")
        send_text(chat_id, out["reply"], buttons=out.get("buttons"))
        return {"ok": True, "choice": m.group(2)}

    def _maybe_send_voice(self, user, chat_id: str, reply: str) -> None:
        from api.niva.services.tts import speak

        bot_api("sendChatAction", {"chat_id": chat_id, "action": "record_voice"})
        audio = speak(user, reply, fmt="ogg", channel="telegram")
        if audio.get("ok"):
            send_voice(chat_id, audio["audio"])
        elif audio.get("user_message"):
            send_text(chat_id, audio["user_message"], silent=True)

    # ---- outbound (proactive)
    def send(self, user, message: OutboundMessage) -> dict[str, Any]:
        from api.models import ChannelIdentity

        ident = ChannelIdentity.objects.filter(user=user, channel=self.id, is_active=True).first()
        if not ident:
            return {"ok": False, "error": "not_linked"}
        text = "You have a new update from Niva. Open Dayflow for details." if message.sensitive else render_for(message.text, self.id)
        res = send_text(ident.external_id, text, buttons=message.actions or None, silent=message.silent)
        ok = all(r.get("ok") or r.get("mock") for r in res) if res else False
        return {"ok": ok, "parts": len(res), "mock": not _token()}

    def status(self, user) -> dict[str, Any]:
        return channel_status(user, self.id)
