"""Niva v4 tools: finance coach + behaviour insights."""

from __future__ import annotations

from typing import Any


def finance_coach(*, user, message: str, intent: dict[str, Any], draft_task=None) -> dict[str, Any]:
    from api.niva.services.finance_coach import coach_reply

    return coach_reply(user, message=message)


def get_insights(*, user, message: str, intent: dict[str, Any], draft_task=None) -> dict[str, Any]:
    """What patterns does Niva see in the user's behaviour? (refreshes if stale/empty)."""
    from datetime import timedelta

    from django.utils import timezone

    from api.niva.services.insights import latest_insights, refresh_insights

    rows = latest_insights(user, 6)
    stale = not rows or rows[0].created_at < timezone.now() - timedelta(hours=24)
    if stale:
        refresh_insights(user)
        rows = latest_insights(user, 6)

    if not rows:
        return {
            "ok": True,
            "user_message": (
                "I don’t see clear patterns yet — I need a bit more history. "
                "Keep adding tasks (with deadlines) and expenses for a couple of weeks, "
                "then tap Sync and ask me again."
            ),
            "response_type": "insights",
            "data": {"insights": []},
        }

    lines = ["Here’s what I notice from your own data:"]
    lines += [f"• {r.text}" for r in rows]
    lines.append("Want me to turn any of these into a plan?")
    return {
        "ok": True,
        "user_message": "\n".join(lines),
        "response_type": "insights",
        "data": {"insights": [{"kind": r.kind, "text": r.text} for r in rows]},
    }
