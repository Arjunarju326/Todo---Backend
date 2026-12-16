"""User-data-grounded profile fit scoring and sensitivity analysis for Advisor."""

from __future__ import annotations

from typing import Any


def fit_score(option_scores: dict[str, float], criteria: list[dict[str, Any]]) -> float:
    """Deterministic weighted average score in [0, 1]."""
    if not criteria:
        return 0.5
    total_w = sum(max(0.0, float(c.get("weight") or 0.0)) for c in criteria) or 1.0
    weighted = sum(
        max(0.0, min(1.0, float(option_scores.get(c["name"], 0.5))))
        * max(0.0, float(c.get("weight") or 0.0))
        for c in criteria
    )
    return round(weighted / total_w, 4)


def _adjust_weight(criteria: list[dict[str, Any]], name: str, delta: float) -> list[dict[str, Any]]:
    out = []
    for c in criteria:
        row = dict(c)
        if row["name"] == name:
            row["weight"] = max(0.01, float(row.get("weight") or 0.1) + delta)
        out.append(row)
    return out


def stable_winner(
    options: list[dict[str, Any]],
    criteria: list[dict[str, Any]],
    *,
    delta: float = 0.15,
) -> bool:
    """Check whether varying the top two weights by +/- delta changes the top-ranked option."""
    if len(options) < 2 or not criteria:
        return True
    base = max(options, key=lambda o: fit_score(o.get("criterion_scores") or {}, criteria))["id"]
    for c in sorted(criteria, key=lambda item: -float(item.get("weight") or 0))[:2]:
        for sign in (1, -1):
            tweaked = _adjust_weight(criteria, c["name"], sign * delta)
            winner = max(options, key=lambda o: fit_score(o.get("criterion_scores") or {}, tweaked))["id"]
            if winner != base:
                return False
    return True


def gather_user_signals(user) -> dict[str, Any]:
    """Read real user signals from transactions, goals, tasks, and memories."""
    signals: dict[str, Any] = {
        "currency": "INR",
        "monthly_surplus": None,
        "income": 0.0,
        "monthly_spend": 0.0,
        "goals": [],
        "open_tasks_count": 0,
        "past_outcomes": [],
    }
    if not user or not getattr(user, "is_authenticated", False):
        return signals

    try:
        from api.niva.services.finance_coach import analyze_budget

        a = analyze_budget(user)
        signals["currency"] = a.get("currency") or "INR"
        signals["income"] = float(a.get("income") or 0)
        signals["monthly_spend"] = float(a.get("spend") or 0)
        if a.get("income"):
            signals["monthly_surplus"] = round(float(a["income"]) - float(a["spend"]), 2)
    except Exception:
        pass

    try:
        from api.models import AssistantMemory, LearningGoal, Task, TaskStatus

        signals["goals"] = [
            {"id": g.id, "title": g.title, "progress": g.progress_percentage}
            for g in LearningGoal.objects.filter(user=user, status="IN_PROGRESS")[:5]
        ]
        signals["open_tasks_count"] = Task.objects.filter(user=user).exclude(status=TaskStatus.DONE).count()
        signals["past_outcomes"] = [
            {"id": m.id, "title": m.title, "content": m.content[:160]}
            for m in AssistantMemory.objects.filter(
                user=user, is_active=True, status="active", category="episodic"
            ).order_by("-updated_at")[:4]
        ]
    except Exception:
        pass
    return signals
