"""Thumbs up/down + corrections, fed back into prompts as "Avoid these mistakes"."""

from __future__ import annotations

import re

from api.models import NivaFeedback

_STOP = set(
    "the a an and or to of in on for is are was be it this that with my me i you your "
    "what how do does can could should would please niva about from at as by".split()
)


def _tokens(text: str) -> set[str]:
    return {
        w
        for w in re.findall(r"[a-z0-9₹]+", (text or "").lower())
        if len(w) > 2 and w not in _STOP
    }


def record_feedback(
    user,
    *,
    rating: int,
    user_message: str = "",
    reply: str = "",
    correction: str = "",
    intent: str = "",
) -> NivaFeedback:
    rating = 1 if int(rating) > 0 else -1
    return NivaFeedback.objects.create(
        user=user,
        rating=rating,
        user_message=(user_message or "")[:2000],
        reply=(reply or "")[:4000],
        correction=(correction or "").strip()[:1500],
        intent=(intent or "")[:60],
    )


def relevant_corrections(user, message: str, limit: int = 3) -> list[NivaFeedback]:
    """Thumbs-down rows (preferring ones with a correction) similar to ``message``."""
    q = _tokens(message)
    if not q:
        return []
    scored: list[tuple[float, NivaFeedback]] = []
    for fb in NivaFeedback.objects.filter(user=user, rating=-1).order_by("-created_at")[:80]:
        t = _tokens(fb.user_message)
        if not t:
            continue
        overlap = len(q & t)
        if overlap < 2 and overlap / max(1, min(len(q), len(t))) < 0.5:
            continue
        score = overlap / len(q | t) + (0.3 if fb.correction else 0.0)
        scored.append((score, fb))
    scored.sort(key=lambda x: -x[0])
    return [fb for _, fb in scored[:limit]]


def avoid_mistakes_text(user, message: str, limit: int = 3) -> str:
    rows = relevant_corrections(user, message, limit)
    if not rows:
        return ""
    lines = []
    for fb in rows:
        if fb.correction:
            lines.append(
                f"- When asked something like “{fb.user_message[:100]}”, the user said your answer "
                f"was wrong. Correct answer/approach: {fb.correction[:240]}"
            )
        else:
            lines.append(
                f"- Don’t answer “{fb.user_message[:100]}” the way you did before "
                f"(“{fb.reply[:120]}”) — the user disliked it."
            )
    return "\n".join(lines)


def stats(user) -> dict[str, int]:
    qs = NivaFeedback.objects.filter(user=user)
    return {
        "up": qs.filter(rating=1).count(),
        "down": qs.filter(rating=-1).count(),
        "corrections": qs.exclude(correction="").count(),
    }
