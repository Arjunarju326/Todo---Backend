"""User-data-grounded profile fit scoring and sensitivity analysis for Advisor."""

from __future__ import annotations

from typing import Any


def normalize_criterion_scores(
    scores: dict[str, Any],
    *,
    scale_max: float | None = None,
) -> dict[str, float]:
    """Normalize criterion scores onto [0.0, 1.0].

    Values > 1.0 are treated as 0-10 (when max <= 10) or 0-100 (when > 10),
    then clamped to [0.0, 1.0].
    """
    numeric: dict[str, float] = {}
    for k, v in (scores or {}).items():
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            numeric[str(k)] = float(v)
    if not numeric:
        return {}
    mx = scale_max if scale_max is not None else max(numeric.values())
    divisor = 1.0
    if mx > 1.0:
        divisor = 10.0 if mx <= 10.0 else 100.0
    return {k: round(max(0.0, min(1.0, v / divisor)), 4) for k, v in numeric.items()}


def fit_score(
    option_scores: dict[str, float],
    criteria: list[dict[str, Any]],
    *,
    scale_max: float | None = None,
) -> float:
    """Deterministic weighted average score in [0, 1]."""
    if not criteria:
        return 0.5
    norm = normalize_criterion_scores(option_scores or {}, scale_max=scale_max)
    total_w = sum(max(0.0, float(c.get("weight") or 0.0)) for c in criteria) or 1.0
    weighted = sum(
        max(0.0, min(1.0, float(norm.get(c["name"], 0.5))))
        * max(0.0, float(c.get("weight") or 0.0))
        for c in criteria
    )
    return round(weighted / total_w, 4)


_REV_ORDER = {"easy": 0, "high": 0, "moderate": 1, "medium": 1, "hard": 2, "low": 2}


def _tie_break_key(opt: dict[str, Any]) -> tuple[int, float, int, int, float, str]:
    cost = opt.get("cost") if isinstance(opt.get("cost"), dict) else {}
    upfront = cost.get("upfront")
    if isinstance(upfront, (int, float)) and not isinstance(upfront, bool):
        cost_key = (0, float(upfront))
    else:
        cost_key = (1, 0.0)
    rev = _REV_ORDER.get(str(opt.get("reversibility") or "moderate").strip().lower(), 1)
    risks = len(opt.get("risks") or [])
    return (cost_key[0], cost_key[1], rev, risks, -float(opt.get("fit_score") or 0.0), str(opt.get("id") or ""))


def sort_options_deterministic(scored_dicts: list[dict[str, Any]], *, tie_epsilon: float = 0.01) -> list[dict[str, Any]]:
    """Order options by fit_score descending, breaking near-ties within ``tie_epsilon`` deterministically."""
    if len(scored_dicts) <= 1:
        return list(scored_dicts)
    ordered = sorted(
        scored_dicts,
        key=lambda o: (-float(o.get("fit_score") or 0.0), _tie_break_key(o)),
    )
    top_score = float(ordered[0].get("fit_score") or 0.0)
    near_top = [o for o in ordered if top_score - float(o.get("fit_score") or 0.0) <= tie_epsilon]
    rest = [o for o in ordered if top_score - float(o.get("fit_score") or 0.0) > tie_epsilon]
    if len(near_top) > 1:
        near_top.sort(key=_tie_break_key)
    return near_top + rest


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
    base = max(
        options,
        key=lambda o: (fit_score(o.get("criterion_scores") or {}, criteria), -_tie_break_key(o)[0], -_tie_break_key(o)[2]),
    )["id"]
    for c in sorted(criteria, key=lambda item: -float(item.get("weight") or 0))[:2]:
        for sign in (1, -1):
            tweaked = _adjust_weight(criteria, c["name"], sign * delta)
            winner = max(
                options,
                key=lambda o: (fit_score(o.get("criterion_scores") or {}, tweaked), -_tie_break_key(o)[0], -_tie_break_key(o)[2]),
            )["id"]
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
