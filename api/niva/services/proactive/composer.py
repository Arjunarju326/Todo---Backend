"""Proactive nudge composer, sensitive text guard, mood window, and promise enforcer."""

from __future__ import annotations

import re
from datetime import timedelta
from typing import Any

from django.utils import timezone

from api.niva.services.companion import detect_mood
from api.niva.services.proactive.triggers import NudgeCandidate

_PROMISE_RE = re.compile(r"\b(?:i'?ll|i will)\s+remind you\b", re.I)


def _trim_words(text: str, max_words: int) -> str:
    words = (text or "").split()
    if len(words) <= max_words:
        return text.strip()
    return " ".join(words[:max_words]).rstrip(".,") + "…"


def compose_nudge(candidate: NudgeCandidate, *, channel: str = "in_app") -> str:
    """Enforce word limits and hide sensitive details on lock-screen push text."""
    if channel == "push":
        if candidate.sensitive:
            return _trim_words(f"{candidate.title}. Open Niva for details.", 38)
        return _trim_words(candidate.body, 38)
    return _trim_words(candidate.body, 78)


def rolling_mood_window(user, *, days: int = 7) -> str:
    """Return dominant recent mood from the user's own messages (max 14-day lifetime)."""
    if not user or not getattr(user, "is_authenticated", False):
        return "neutral"
    from api.models import NivaCompanionSettings, NivaTrace

    s = NivaCompanionSettings.objects.filter(user=user).first()
    if s is not None and not getattr(s, "wellbeing_awareness", True):
        return "neutral"

    cutoff = timezone.now() - timedelta(days=min(days, 14))
    previews = list(
        NivaTrace.objects.filter(user=user, created_at__gte=cutoff)
        .order_by("-created_at")
        .values_list("message_preview", flat=True)[:25]
    )
    counts: dict[str, int] = {}
    for msg in previews:
        m = detect_mood(msg or "")
        if m != "neutral":
            counts[m] = counts.get(m, 0) + 1
    if not counts:
        return "neutral"
    return max(counts.items(), key=lambda kv: kv[1])[0]


def ensure_promise_recorded(user, reply_text: str, *, source_message: str = "") -> bool:
    """Create a ``NivaOpenLoop`` whenever Niva's reply promises a future reminder."""
    if not user or not getattr(user, "is_authenticated", False):
        return False
    if not _PROMISE_RE.search(reply_text or ""):
        return False
    from api.models import NivaOpenLoop

    summary = (source_message or reply_text).strip()[:360]
    NivaOpenLoop.objects.create(
        user=user,
        kind="promise",
        text=summary,
        due_at=timezone.now() + timedelta(days=1),
        status="open",
        metadata={"reply_excerpt": (reply_text or "")[:200]},
    )
    return True
