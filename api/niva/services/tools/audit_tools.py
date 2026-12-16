"""Audit inspection and undo tool handlers."""

from __future__ import annotations

from typing import Any

from api.niva.services.audit.log import execute_undo, list_audit


def audit_list(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del message, intent, draft_task
    rows = list_audit(user, limit=15)
    if not rows:
        return {"ok": True, "tool": "audit_list", "response_type": "text", "user_message": "I haven't recorded any actions yet.", "data": {"items": []}}
    lines = [f"• {r['createdAt'][:16]} — {r['tool']}: {r['summary'][:90]}" for r in rows[:8]]
    return {
        "ok": True,
        "tool": "audit_list",
        "response_type": "text",
        "user_message": "\n".join(lines),
        "data": {"items": rows},
    }


def audit_undo(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del message, draft_task
    entities = (intent or {}).get("entities") or {}
    audit_id = entities.get("audit_id")
    res = execute_undo(user, audit_id=audit_id)
    res["tool"] = "audit_undo"
    res["response_type"] = "memory_confirmation" if res.get("ok") else "error"
    return res
