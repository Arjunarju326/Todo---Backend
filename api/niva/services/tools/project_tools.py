"""Search what Dayflow actually contains: screens, tables, APIs."""

from __future__ import annotations

from typing import Any

import re

from api.niva.services.project_index import format_project_answer, search_project

_API_ASK = re.compile(
    r"\b(apis?|endpoints?|url routes?|routes?|http)\b",
    re.I,
)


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
    if _API_ASK.search(query):
        return {
            "ok": True,
            "tool": "project_search",
            "response_type": "project_answer",
            "user_message": "I don’t share API routes.",
            "data": {"query": query, "hits": []},
            "sources": [],
        }
    hits = search_project(query, top_k=5)
    from api.views import is_super_admin

    if not is_super_admin(user):
        hits = [hit for hit in hits if hit.get("kind") == "screen"]
        if not hits:
            return {
                "ok": True, "tool": "project_search", "response_type": "project_answer",
                "user_message": "I keep internal implementation details private. Tell me what you want to do in Dayflow and I'll help you find the right screen.",
                "data": {}, "sources": [],
            }
    reply = format_project_answer(query, hits)
    return {
        "ok": True,
        "tool": "project_search",
        "response_type": "project_answer",
        "user_message": reply,
        "data": {
            "query": query,
            "hits": [
                {"title": h.get("title"), "kind": h.get("kind"), "lead": h.get("lead")}
                for h in hits
            ],
        },
        "sources": [
            {"type": "project", "label": h.get("title") or "Dayflow", "ref": h.get("source_id") or ""}
            for h in hits[:4]
        ],
    }
