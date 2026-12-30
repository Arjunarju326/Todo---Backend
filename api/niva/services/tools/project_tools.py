"""Search what Dayflow actually contains: screens for everyone, internals for the superadmin."""

from __future__ import annotations

from typing import Any

import re

from api.niva.services.project_index import (
    format_project_answer,
    is_internals_question,
    public_lead,
    search_project,
)

_API_ASK = re.compile(
    r"\b(apis?|endpoints?|url routes?|routes?|http)\b",
    re.I,
)

INTERNALS_DENIED = (
    "That's internal Dayflow information (how the app and I are built), and only the admin can see it. "
    "I can still help you find any screen, or with your tasks, plans, money and habits."
)


def _is_super_admin(user) -> bool:
    try:
        from api.views import is_super_admin

        return bool(is_super_admin(user))
    except Exception:
        return False


def _reply(query: str, message: str, hits: list[dict[str, Any]], *, denied: bool = False) -> dict[str, Any]:
    return {
        "ok": True,
        "tool": "project_search",
        "response_type": "project_answer",
        "user_message": message,
        "data": {
            "query": query,
            "denied": denied,
            "hits": [{"title": h.get("title"), "kind": h.get("kind"), "lead": h.get("lead")} for h in hits],
        },
        "sources": [
            {"type": "project", "label": h.get("title") or "Dayflow", "ref": h.get("source_id") or ""}
            for h in hits[:4]
        ],
    }


def project_search(
    *,
    user=None,
    message: str = "",
    intent: dict | None = None,
    draft_task=None,
) -> dict[str, Any]:
    del draft_task
    entities = (intent or {}).get("entities") or {}
    query = str(entities.get("query") or message or "").strip()
    admin = _is_super_admin(user)
    if not admin and is_internals_question(query):
        return _reply(query, INTERNALS_DENIED, [], denied=True)
    if admin and _API_ASK.search(query) and not re.search(r"\b(table|tables|screen|where do i)\b", query, re.I):
        return _reply(query, "I don’t share API routes.", [])
    hits = search_project(query, top_k=5)
    if admin:
        return _reply(query, format_project_answer(query, hits), hits)
    screens = [dict(h, lead=public_lead(h.get("lead") or "")) for h in hits if h.get("kind") == "screen"]
    if not screens:
        return _reply(query, "I couldn’t find a Dayflow screen for that. Tell me what you want to do and I’ll help.", [])
    lines = [screens[0]["lead"]] + [f"• {s['lead']}" for s in screens[1:3] if s["lead"] != screens[0]["lead"]]
    return _reply(query, "\n".join(lines), screens)
