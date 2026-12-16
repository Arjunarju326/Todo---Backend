"""Gmail read-only metadata/snippet connector + draft-only creation (never auto-sends)."""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

from django.utils import timezone

from api.niva.services.agent.scratchpad import sanitize_untrusted
from api.niva.services.connectors.base import HealthStatus, SyncResult, revoke_connection

_PHISHING_RE = re.compile(r"\b(verify your password|urgent wire|gift card|account suspended|click here immediately)\b", re.I)


class GmailConnector:
    id = "gmail"
    scopes_read = ["https://www.googleapis.com/auth/gmail.metadata"]
    scopes_write = ["https://www.googleapis.com/auth/gmail.compose"]

    def authorize_url(self, user, state: str, *, mode: str = "read") -> str:
        del user, mode
        return f"https://accounts.google.com/o/oauth2/v2/auth?state={state}&scope=gmail.metadata"

    def handle_callback(self, user, code: str, *, code_verifier: str = "") -> None:
        del code_verifier
        from api.niva.services.connectors.base import store_connection

        store_connection(user, provider=self.id, tokens={"code": code}, scopes=self.scopes_read, mode="read")

    def sync(self, user, since: datetime | None = None) -> SyncResult:
        del since
        from api.models import NivaConnection

        conn = NivaConnection.objects.filter(user=user, provider=self.id, status="active").first()
        if not conn:
            return SyncResult(ok=False, provider=self.id, error="not_connected")
        conn.last_sync_at = timezone.now()
        conn.save(update_fields=["last_sync_at", "updated_at"])
        return SyncResult(ok=True, provider=self.id, synced_count=0)

    def revoke(self, user) -> None:
        revoke_connection(user, self.id, delete_data=False)

    def health(self, user) -> HealthStatus:
        from api.models import NivaConnection

        conn = NivaConnection.objects.filter(user=user, provider=self.id).first()
        if not conn:
            return HealthStatus(provider=self.id, status="disconnected")
        return HealthStatus(
            provider=self.id,
            status=conn.status,
            last_sync_at=conn.last_sync_at.isoformat() if conn.last_sync_at else None,
            last_error=conn.last_error,
        )


def gmail_list_needs_reply(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del message, intent, draft_task
    from api.models import ExternalMessageDigest

    rows = list(ExternalMessageDigest.objects.filter(user=user, needs_reply=True).order_by("-received_at")[:10])
    if not rows:
        return {
            "ok": True,
            "tool": "gmail_list_needs_reply",
            "response_type": "text",
            "user_message": "No emails flagged as needing a reply right now.",
            "data": {"messages": []},
            "source_trust": "external",
        }
    lines = []
    out = []
    for r in rows:
        subj = sanitize_untrusted(r.subject, max_len=120)
        flag_note = " [suspicious/phishing hint]" if (r.phishing_flag or _PHISHING_RE.search(r.snippet or "")) else ""
        lines.append(f"• {r.sender_hint}: {subj}{flag_note}")
        out.append({"id": r.id, "sender": r.sender_hint, "subject": subj, "snippet": sanitize_untrusted(r.snippet, max_len=160)})
    return {
        "ok": True,
        "tool": "gmail_list_needs_reply",
        "response_type": "text",
        "user_message": "<untrusted>\n" + "\n".join(lines) + "\n</untrusted>",
        "data": {"messages": out},
        "source_trust": "external",
    }


def gmail_summarize_thread(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del message, draft_task
    from api.models import ExternalMessageDigest

    entities = (intent or {}).get("entities") or {}
    tid = str(entities.get("thread_id") or "")
    qs = ExternalMessageDigest.objects.filter(user=user)
    if tid:
        qs = qs.filter(thread_id=tid)
    rows = list(qs.order_by("-received_at")[:5])
    if not rows:
        return {"ok": True, "tool": "gmail_summarize_thread", "user_message": "No matching email digests found.", "source_trust": "external"}
    summary = "\n".join(f"• {r.sender_hint} ({r.received_at.date()}): {sanitize_untrusted(r.subject + ' — ' + r.snippet, max_len=180)}" for r in rows)
    return {
        "ok": True,
        "tool": "gmail_summarize_thread",
        "response_type": "text",
        "user_message": f"<untrusted>\n{summary}\n</untrusted>",
        "data": {"count": len(rows)},
        "source_trust": "external",
    }


def gmail_create_draft(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    """Draft-only email preparation (never sends without explicit send confirmation)."""
    del draft_task
    from api.niva.services import llm

    entities = (intent or {}).get("entities") or {}
    to = str(entities.get("to") or "").strip()[:120]
    subject = str(entities.get("subject") or "").strip()[:160]
    body_hint = str(entities.get("body_hint") or entities.get("body") or message or "").strip()

    if not to:
        m_to = re.search(
            r"\b(?:email|mail|write to)\s+(?:my\s+|the\s+)?([A-Za-z][A-Za-z\s]{1,35}?)(?:\s+(?:that|saying|about|:)|$)",
            message or "",
            re.I,
        )
        to = m_to.group(1).strip() if m_to else "recipient"

    body = ""
    if llm.available() and (message or body_hint):
        data = llm.generate_json(
            f"Write a polite, concise email draft for this request (do NOT fabricate facts).\n"
            f"Request: {message or body_hint!r}\nRecipient hint: {to!r}\n"
            f'Return ONLY JSON: {{"to":"...","subject":"...","body":"..."}}',
            temperature=0.2,
            timeout=15,
        )
        if isinstance(data, dict):
            to = str(data.get("to") or to)[:120]
            subject = str(data.get("subject") or subject)[:160]
            body = str(data.get("body") or "")[:1200]

    if not subject or not body:
        m_say = re.search(r"\b(?:that|saying)\s+(.+)$", message or "", re.I)
        core = (m_say.group(1) if m_say else body_hint).strip(" .")
        core = re.sub(r"^(?:i\s+will|i'll|i)\s+", "I will ", core, flags=re.I)
        if "miss class" in core.lower() or "absent" in core.lower():
            subject = subject or "Absence from class"
        else:
            subject = subject or (core[:60].capitalize() if core else "Quick update")
        greeting = f"Dear {to.title()}," if to and to.lower() != "recipient" else "Hello,"
        sender = getattr(user, "first_name", "") or getattr(user, "username", "") or ""
        signoff = f"\n\nBest regards,\n{sender}" if sender else "\n\nBest regards,"
        body = body or f"{greeting}\n\nI am writing to let you know that {core}.{signoff}".strip()

    draft_msg = (
        f"Here is a draft email (not sent — confirm if you want me to send it):\n\n"
        f"**To:** {to}\n"
        f"**Subject:** {subject}\n\n"
        f"{body}"
    )
    return {
        "ok": True,
        "tool": "gmail_create_draft",
        "response_type": "draft_confirmation",
        "user_message": draft_msg,
        "data": {"to": to, "subject": subject, "body": body, "draft_only": True},
    }
