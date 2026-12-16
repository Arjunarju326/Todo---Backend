"""Phase 4 Advisor & Options engine: decision frame, 2-pass option generation, fit scoring."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import timedelta
from typing import Any

from django.utils import timezone

from api.niva.services.advisor.profile_fit import (
    fit_score,
    gather_user_signals,
    normalize_criterion_scores,
    sort_options_deterministic,
    stable_winner,
)

DECISION_TEMPLATES: dict[str, list[dict[str, Any]]] = {
    "purchase": [
        {"name": "total cost", "weight": 0.35},
        {"name": "reliability & quality", "weight": 0.25},
        {"name": "timing & urgency", "weight": 0.20},
        {"name": "reversibility / resale", "weight": 0.20},
    ],
    "career": [
        {"name": "growth & learning", "weight": 0.30},
        {"name": "goal alignment", "weight": 0.25},
        {"name": "time cost", "weight": 0.20},
        {"name": "reversibility & risk", "weight": 0.25},
    ],
    "money": [
        {"name": "risk & safety", "weight": 0.35},
        {"name": "expected return", "weight": 0.25},
        {"name": "liquidity", "weight": 0.20},
        {"name": "goal alignment", "weight": 0.20},
    ],
    "time": [
        {"name": "deadlines", "weight": 0.35},
        {"name": "energy fit", "weight": 0.25},
        {"name": "impact", "weight": 0.25},
        {"name": "dependencies", "weight": 0.15},
    ],
    "health_habits": [
        {"name": "evidence", "weight": 0.30},
        {"name": "sustainability", "weight": 0.35},
        {"name": "effort", "weight": 0.20},
        {"name": "risk", "weight": 0.15},
    ],
    "travel": [
        {"name": "cost", "weight": 0.30},
        {"name": "time & convenience", "weight": 0.30},
        {"name": "safety", "weight": 0.25},
        {"name": "flexibility", "weight": 0.15},
    ],
    "social": [
        {"name": "values fit", "weight": 0.35},
        {"name": "impact on others", "weight": 0.35},
        {"name": "timing", "weight": 0.30},
    ],
}

HIGH_STAKES_RE = re.compile(
    r"\b(invest|loan|mortgage|salary|medical|doctor|surgery|legal|lawsuit|tax|divorce|quit job)\b",
    re.I,
)


@dataclass
class Option:
    id: str
    title: str
    summary: str
    pros: list[str]
    cons: list[str]
    cost: dict[str, Any] | None = None
    time_effort: str | None = None
    risks: list[str] = field(default_factory=list)
    reversibility: str = "moderate"
    fit_score: float = 0.5
    fit_reasons: list[str] = field(default_factory=list)
    evidence: list[dict[str, Any]] = field(default_factory=list)
    confidence: float = 0.7
    next_steps: list[str] = field(default_factory=list)
    criterion_scores: dict[str, float] = field(default_factory=dict)


def classify_decision_type(question: str) -> str:
    q = (question or "").lower()
    if re.search(r"\b(buy|laptop|phone|purchase|worth it|upgrade|sale|rent vs buy)\b", q):
        return "purchase"
    if re.search(r"\b(invest|save|sip|mutual fund|fd|loan|repay|budget|money)\b", q):
        return "money"
    if re.search(r"\b(job|career|course|exam|study|degree|switch)\b", q):
        return "career"
    if re.search(r"\b(week|schedule|time|today|focus|prioriti[sz]e)\b", q):
        return "time"
    if re.search(r"\b(habit|sleep|gym|diet|workout|health)\b", q):
        return "health_habits"
    if re.search(r"\b(trip|travel|flight|train|hotel|vacation)\b", q):
        return "travel"
    return "purchase"


def _budget_cap_from_text(question: str, signals: dict[str, Any]) -> float | None:
    m = re.search(r"\bunder\s+₹?\s*([\d,]+)\b", question or "", re.I)
    if m:
        try:
            return float(m.group(1).replace(",", ""))
        except ValueError:
            pass
    if signals.get("monthly_surplus") is not None and signals["monthly_surplus"] > 0:
        return float(signals["monthly_surplus"])
    return None


def _build_default_options(question: str, dtype: str, criteria: list[dict[str, Any]], signals: dict[str, Any]) -> list[Option]:
    cur = signals.get("currency") or "INR"
    surplus = signals.get("monthly_surplus")
    fit_note = (
        f"Monthly surplus is {surplus:.0f} {cur}"
        if surplus is not None
        else f"Open tasks count: {signals.get('open_tasks_count', 0)}"
    )
    c_names = [c["name"] for c in criteria]
    base_opts = [
        Option(
            id="opt_status_quo",
            title="Keep current setup (wait & observe)",
            summary="Delay the commitment and gather more clarity or wait for a lower-cost window.",
            pros=["Zero immediate spend", "Fully reversible"],
            cons=["Existing friction or delay continues"],
            cost={"upfront": 0, "ongoing": 0, "currency": cur},
            time_effort="minimal",
            risks=["Opportunity or urgency cost if deadline is close"],
            reversibility="easy",
            fit_reasons=[fit_note],
            criterion_scores={c_names[0]: 0.9, c_names[1]: 0.55, c_names[2]: 0.6, c_names[-1]: 0.95},
            next_steps=["Set a review date in 7 days"],
        ),
        Option(
            id="opt_low_cost",
            title="Low-cost / refurbished / incremental step",
            summary="Take the smallest viable version (e.g. refurbished, trial, or split commitment) to reduce downside.",
            pros=["Protects budget", "Faster than waiting indefinitely"],
            cons=["May require careful vetting or trade-offs on specs"],
            cost={"upfront": None, "ongoing": 0, "currency": cur},
            time_effort="1-2 hours",
            risks=["Verify warranty or quality before committing"],
            reversibility="moderate",
            fit_reasons=[fit_note],
            criterion_scores={c_names[0]: 0.8, c_names[1]: 0.72, c_names[2]: 0.82, c_names[-1]: 0.75},
            next_steps=["Compare 2 verified low-cost alternatives"],
        ),
        Option(
            id="opt_full_commit",
            title="Commit now (full / standard option)",
            summary="Proceed directly with the primary full option now.",
            pros=["Immediate problem resolution", "Lower short-term uncertainty"],
            cons=["Higher upfront cost or commitment"],
            cost={"upfront": None, "ongoing": 0, "currency": cur},
            time_effort="moderate",
            risks=["Harder to reverse if needs change"],
            reversibility="hard",
            fit_reasons=[fit_note],
            criterion_scores={c_names[0]: 0.45, c_names[1]: 0.85, c_names[2]: 0.75, c_names[-1]: 0.4},
            next_steps=["Verify hard constraints before paying"],
        ),
        Option(
            id="opt_creative_hybrid",
            title="Hybrid / temporary bridge",
            summary="Use a short-term rental, borrow, or staged milestone until key unknowns clear up.",
            pros=["Covers immediate deadline without locking in"],
            cons=["Requires a second step later"],
            cost={"upfront": 0, "ongoing": None, "currency": cur},
            time_effort="low",
            risks=["Small coordination overhead"],
            reversibility="easy",
            fit_reasons=[fit_note],
            criterion_scores={c_names[0]: 0.75, c_names[1]: 0.70, c_names[2]: 0.85, c_names[-1]: 0.85},
            next_steps=["Check short-term bridge availability"],
        ),
    ]
    return base_opts


def _llm_options(question: str, dtype: str, criteria: list[dict[str, Any]], signals: dict[str, Any]) -> list[Option] | None:
    from api.niva.services import llm

    if not llm.available():
        return None
    c_names = [c["name"] for c in criteria]
    example_scores = ", ".join(
        f'"{c}": {round(0.85 - 0.1 * (i % 3), 2)}' for i, c in enumerate(c_names)
    )
    prompt = f"""You are Niva's structured decision advisor.
Question: {question!r}
Decision type: {dtype}
Criteria: {c_names}
User real signals: {signals}

Generate 4 distinct realistic options:
1. status quo / wait
2. cheap or low-effort option
3. full / premium option
4. creative hybrid alternative

IMPORTANT: criterion_scores MUST be decimals from 0.0 to 1.0 (e.g. {{{example_scores}}}).
Score trade-offs honestly so stronger and weaker options get different numbers (never 1.0 across all options).

Return ONLY JSON:
{{"options":[{{
  "id":"short_slug",
  "title":"...",
  "summary":"1 sentence",
  "pros":["..."],
  "cons":["..."],
  "cost":{{"upfront":0,"currency":"INR"}},
  "reversibility":"easy|moderate|hard",
  "risks":["..."],
  "fit_reasons":["tie to user signals"],
  "next_steps":["..."],
  "criterion_scores":{{{example_scores}}}
}}]}}"""
    data = llm.generate_json(prompt, temperature=0.2, timeout=25)
    if not isinstance(data, dict) or not isinstance(data.get("options"), list):
        return None
    out: list[Option] = []
    seen_titles: set[str] = set()
    for idx, raw in enumerate(data["options"][:6]):
        if not isinstance(raw, dict) or not raw.get("title"):
            continue
        title = str(raw["title"]).strip()
        if title.lower() in seen_titles:
            continue
        seen_titles.add(title.lower())
        scores = raw.get("criterion_scores") if isinstance(raw.get("criterion_scores"), dict) else {}
        out.append(
            Option(
                id=str(raw.get("id") or f"opt_{idx + 1}")[:60],
                title=title[:120],
                summary=str(raw.get("summary") or "")[:240],
                pros=[str(x)[:120] for x in (raw.get("pros") or [])[:4]],
                cons=[str(x)[:120] for x in (raw.get("cons") or [])[:4]],
                cost=raw.get("cost") if isinstance(raw.get("cost"), dict) else None,
                risks=[str(x)[:120] for x in (raw.get("risks") or [])[:3]],
                reversibility=str(raw.get("reversibility") or "moderate")[:20],
                fit_reasons=[str(x)[:140] for x in (raw.get("fit_reasons") or [])[:3]],
                next_steps=[str(x)[:120] for x in (raw.get("next_steps") or [])[:3]],
                criterion_scores={str(k): float(v) for k, v in scores.items() if isinstance(v, (int, float)) and not isinstance(v, bool)},
            )
        )
    return out if len(out) >= 3 else None


def run_advisor(
    question: str,
    *,
    user=None,
    constraints: list[str] | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Generate decision frame, pruned & scored options, sensitivity note, and recommendation."""
    from api.models import NivaDecision

    q = (question or "").strip()
    if not q:
        return {"ok": False, "user_message": "Tell me what decision you're weighing."}

    dtype = classify_decision_type(q)
    criteria = [dict(c) for c in DECISION_TEMPLATES.get(dtype, DECISION_TEMPLATES["purchase"])]
    signals = gather_user_signals(user)
    cap = _budget_cap_from_text(q, signals)
    frame = {
        "decision": q[:200],
        "decision_type": dtype,
        "constraints": list(constraints or []) + ([f"budget cap ~{cap:.0f} {signals['currency']}"] if cap else []),
        "criteria": criteria,
        "unknowns": ["Exact prices/dates not verified externally"] if signals.get("monthly_surplus") is None else [],
    }

    opts = _llm_options(q, dtype, criteria, signals) or _build_default_options(q, dtype, criteria, signals)
    batch_scores = [v for opt in opts[:6] for v in (opt.criterion_scores or {}).values() if isinstance(v, (int, float))]
    scale_max = max(batch_scores) if batch_scores else 1.0
    # Deterministic fit score computation on normalized [0, 1] scores
    scored_dicts: list[dict[str, Any]] = []
    for opt in opts[:6]:
        opt.criterion_scores = normalize_criterion_scores(opt.criterion_scores, scale_max=scale_max)
        opt.fit_score = fit_score(opt.criterion_scores, criteria, scale_max=scale_max)
        scored_dicts.append(asdict(opt))
    scored_dicts = sort_options_deterministic(scored_dicts, tie_epsilon=0.01)

    top = scored_dicts[0]
    stable = stable_winner(scored_dicts, criteria, delta=0.15)
    high_stakes = bool(HIGH_STAKES_RE.search(q))
    sensitivity_note = (
        f"Recommendation ({top['title']}) is stable even if your top two priorities shift by ±15%."
        if stable
        else f"{top['title']} leads slightly, though shifting your top priority by ±15% changes the winner."
    )
    if high_stakes:
        rec_line = f"What I'd look at next: {top['title']} (fit {top['fit_score']:.2f}). For major financial, legal, or medical choices, confirm with a qualified professional."
    else:
        rec_line = f"Recommended: {top['title']} (fit {top['fit_score']:.2f}). {sensitivity_note}"

    decision_id = None
    if persist and user is not None and getattr(user, "is_authenticated", False):
        row = NivaDecision.objects.create(
            user=user,
            question=q[:500],
            decision_type=dtype,
            frame=frame,
            options=scored_dicts,
            recommended_option_id=top["id"],
            rationale=rec_line,
            followup_at=timezone.now() + timedelta(days=14),
        )
        decision_id = row.id

    opt_lines = [
        f"{i + 1}. {o['title']} (fit {o['fit_score']:.2f}, reversibility: {o['reversibility']}) — {o['summary']}"
        for i, o in enumerate(scored_dicts[:4])
    ]
    user_msg = "\n".join([f"Decision frame ({dtype}):", *opt_lines, "", rec_line])
    return {
        "ok": True,
        "tool": "advisor_options",
        "response_type": "options",
        "user_message": user_msg,
        "data": {
            "decision_id": decision_id,
            "frame": frame,
            "options": scored_dicts,
            "recommended": top["id"],
            "stable_winner": stable,
            "sensitivity": sensitivity_note,
            "high_stakes": high_stakes,
        },
    }


def record_decision_outcome(user, decision_id: int, *, chosen_option_id: str = "", outcome_notes: str = "") -> dict[str, Any]:
    from api.models import NivaDecision
    from api.niva.services.memory.updater import upsert_canonical_memory

    row = NivaDecision.objects.filter(user=user, id=decision_id).first()
    if not row:
        return {"ok": False, "error": "Decision not found."}
    if chosen_option_id:
        row.chosen_option_id = chosen_option_id[:64]
    if outcome_notes:
        row.outcome_notes = outcome_notes[:2000]
        upsert_canonical_memory(
            user=user,
            title=f"Outcome: {row.question[:80]}",
            content=f"Chose {row.chosen_option_id or 'an option'}: {outcome_notes}",
            category="episodic",
            tags=["decision_outcome"],
            explicit=True,
            source_kind="user_explicit",
            evidence_ids=[f"decision:{row.id}"],
            importance=7,
        )
    row.save()
    return {"ok": True, "decision_id": row.id, "chosen": row.chosen_option_id}


def advisor_options(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del draft_task
    entities = (intent or {}).get("entities") or {}
    q = str(entities.get("query") or message or "").strip()
    return run_advisor(q, user=user)
