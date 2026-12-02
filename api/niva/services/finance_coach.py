"""Finance coach — numbers come from the DB in plain Python, the LLM only explains them.

``analyze_budget`` is deterministic: income, spend per category, savings rate,
50/30/20 comparison, emergency-fund target (6 months of expenses) and a
month-end spend projection. ``coach_reply`` turns that into advice on how to
save and where to invest (options with risk / trade-offs, live rates via search).
"""

from __future__ import annotations

import calendar
import re
from decimal import Decimal
from typing import Any

from django.db.models import Sum
from django.utils import timezone

from api.models import AssistantMemory, Transaction, TransactionType
from api.niva.services.finance import (
    EXPENSE_TYPES,
    get_currency,
    get_monthly_income_setting,
    money,
    period_bounds,
    spending_summary,
    sum_amount,
    txs_in_period,
)

DISCLAIMER = (
    "I’m not a licensed financial advisor — this is general guidance, "
    "not personalised advice. Check big decisions with a SEBI-registered advisor."
)

NEEDS_RE = re.compile(
    r"rent|emi|loan|bill|utilit|electric|water|gas|grocer|food|transport|fuel|petrol|"
    r"health|medic|insur|educat|school|fee|mobile|recharge|internet|wifi|maintenance",
    re.I,
)
SAVING_RE = re.compile(r"sav|invest|sip|mutual|fund|fd|ppf|rd|stock|gold", re.I)


def _kind_of(category: str) -> str:
    c = category or ""
    if SAVING_RE.search(c):
        return "savings"
    if NEEDS_RE.search(c):
        return "needs"
    return "wants"


def _avg_monthly_expense(user, months: int = 3) -> tuple[float, int]:
    """Average of the last N full calendar months that actually have spending."""
    now = timezone.localtime()
    totals: list[float] = []
    y, m = now.year, now.month
    for _ in range(months):
        m -= 1
        if m == 0:
            m, y = 12, y - 1
        from datetime import datetime

        start = timezone.make_aware(datetime(y, m, 1))
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        end = timezone.make_aware(datetime(ny, nm, 1))
        total = sum_amount(txs_in_period(user, start, end).filter(type__in=EXPENSE_TYPES))
        if total > 0:
            totals.append(float(total))
    if not totals:
        return 0.0, 0
    return sum(totals) / len(totals), len(totals)


def analyze_budget(user) -> dict[str, Any]:
    """Deterministic monthly budget analysis for ``user``."""
    now = timezone.localtime()
    currency = get_currency(user)
    # Early in the month (or before anything is logged this month) a calendar-month view is
    # empty/misleading, so look at the rolling last 30 days instead.
    summary = spending_summary(user, period="this_month")
    rolling = False
    if now.day < 7 or not (summary["expense_total"] or summary["income_total"]):
        wide = spending_summary(user, period="last_30_days")
        if wide["expense_total"] or wide["income_total"]:
            summary, rolling = wide, True
    spent = float(summary["expense_total"])
    logged_income = float(summary["income_total"])
    setting_income = float(get_monthly_income_setting(user))

    income = logged_income if logged_income > 0 else setting_income
    income_source = "logged" if logged_income > 0 else ("settings" if setting_income > 0 else "none")

    by_cat = []
    kinds = {"needs": 0.0, "wants": 0.0, "savings": 0.0}
    for g in summary["groups"]:
        total = float(g["total"])
        kind = _kind_of(g["key"])
        kinds[kind] += total
        by_cat.append(
            {
                "category": g["key"],
                "total": total,
                "pct_of_income": round(total / income * 100, 1) if income > 0 else None,
                "kind": kind,
            }
        )

    days_in_month = calendar.monthrange(now.year, now.month)[1]
    # A projection from the first few days of a month is noise — wait for a week of data.
    projected = (
        round(spent / now.day * days_in_month, 2)
        if spent and now.day >= 7 and not rolling
        else 0.0
    )

    avg_exp, months_used = _avg_monthly_expense(user)
    # Prefer real history; otherwise what we've actually seen (never an inflated early projection).
    baseline = avg_exp or projected or spent
    emergency_target = round(baseline * 6, 2)

    saved_amount = income - spent if income > 0 else None
    savings_rate = round(saved_amount / income * 100, 1) if income > 0 and saved_amount is not None else None

    try:
        from api.models import UserSettings

        s = UserSettings.objects.filter(user=user).first()
        savings_target = float(s.savings_target) if s else 0.0
        emi = float(s.monthly_emi_commitment) if s else 0.0
    except Exception:
        savings_target, emi = 0.0, 0.0

    suggested_save = round(max(income * 0.20, savings_target), 2) if income > 0 else 0.0
    months_to_ef = (
        round(emergency_target / suggested_save, 1)
        if suggested_save > 0 and emergency_target > 0
        else None
    )

    needs_pct = round(kinds["needs"] / income * 100, 1) if income > 0 else None
    wants_pct = round(kinds["wants"] / income * 100, 1) if income > 0 else None
    save_pct = savings_rate

    return {
        "currency": currency,
        "has_data": bool(spent or logged_income),
        "income": income,
        "income_source": income_source,
        "spent_this_month": spent,
        "period_label": "in the last 30 days" if rolling else "so far this month",
        "projected_month_spend": projected,
        "saved_so_far": saved_amount,
        "savings_rate_pct": savings_rate,
        "by_category": by_cat[:8],
        "rule_50_30_20": {
            "needs_pct": needs_pct,
            "wants_pct": wants_pct,
            "savings_pct": save_pct,
            "target": {"needs": 50, "wants": 30, "savings": 20},
        },
        "avg_monthly_expense": round(avg_exp, 2),
        "avg_months_used": months_used,
        "emergency_fund_target": emergency_target,
        "suggested_monthly_save": suggested_save,
        "months_to_emergency_fund": months_to_ef,
        "emi_commitment": emi,
        "emi_pct_of_income": round(emi / income * 100, 1) if income > 0 and emi else None,
        "day_of_month": now.day,
        "days_in_month": days_in_month,
    }


def numbers_block(a: dict[str, Any]) -> str:
    c = a["currency"]
    lines = []
    if a["income"] > 0:
        lines.append(f"Monthly income: {money(a['income'], c)} ({a['income_source']})")
    lines.append(
        f"Spent {a.get('period_label', 'so far this month')}: {money(a['spent_this_month'], c)}"
    )
    if a["projected_month_spend"]:
        lines.append(f"Projected month-end spend: {money(a['projected_month_spend'], c)}")
    if a["savings_rate_pct"] is not None:
        lines.append(
            f"Saved so far: {money(a['saved_so_far'], c)} (savings rate {a['savings_rate_pct']}%)"
        )
    r = a["rule_50_30_20"]
    if r["needs_pct"] is not None:
        lines.append(
            f"50/30/20 check — needs {r['needs_pct']}% (target 50), wants {r['wants_pct']}% "
            f"(target 30), savings {r['savings_pct']}% (target 20)"
        )
    if a["by_category"]:
        lines.append(
            "Top categories: "
            + "; ".join(
                f"{g['category']} {money(g['total'], c)}"
                + (f" ({g['pct_of_income']}% of income)" if g["pct_of_income"] is not None else "")
                for g in a["by_category"][:5]
            )
        )
    if a["emergency_fund_target"]:
        lines.append(
            f"Emergency-fund target (6 months of expenses): {money(a['emergency_fund_target'], c)}"
        )
    if a["suggested_monthly_save"]:
        extra = (
            f" → about {a['months_to_emergency_fund']} months to build the emergency fund"
            if a["months_to_emergency_fund"]
            else ""
        )
        lines.append(f"Suggested monthly saving: {money(a['suggested_monthly_save'], c)}{extra}")
    if a["emi_pct_of_income"] is not None:
        lines.append(f"EMI commitment: {money(a['emi_commitment'], c)} ({a['emi_pct_of_income']}% of income)")
    return "\n".join(lines)


def _goals_text(user) -> str:
    try:
        rows = AssistantMemory.objects.filter(
            user=user, is_active=True, status="active", category__in=["goal", "active_context"]
        ).order_by("-importance")[:4]
        return "; ".join(m.content[:140] for m in rows)
    except Exception:
        return ""


ASSET_RE = re.compile(
    r"\b(bitcoin|btc|crypto(?:currency)?|ethereum|gold|silver|stocks?|shares?|nifty(?: 50)?|sensex|"
    r"mutual funds?|index funds?|etfs?|real estate|property|ppf|nps|elss|fixed deposits?|fd|sip)\b",
    re.I,
)


def _asset_in(message: str) -> str | None:
    m = ASSET_RE.search(message or "")
    return m.group(1).lower() if m else None


def _live_rates(user, message: str = "") -> dict[str, Any] | None:
    """Current India rates via search. Treated as untrusted reference text only."""
    asset = _asset_in(message)
    query = (
        f"{asset} current price outlook risks India"
        if asset
        else "current PPF interest rate, bank fixed deposit rates, Nifty 50 index fund long-term returns India"
    )
    try:
        from api.niva.services.research.filtering import filter_results
        from api.niva.services.research.tavily import search

        return filter_results(
            search(
                query,
                user=user,
                topic="general",
                max_results=4,
                cache_ttl_minutes=360,
            )
        )
    except Exception:
        return None


def _focused_fallback(a: dict[str, Any], rates: dict[str, Any] | None, message: str) -> str | None:
    """Offline answer for narrow questions. Uses only the user's own numbers and live search text."""
    c = a["currency"]
    lower = (message or "").lower()
    asset = _asset_in(message)
    if re.search(r"\bemergency fund\b", lower):
        if not a["emergency_fund_target"]:
            return None
        txt = (
            f"Your emergency-fund target is {money(a['emergency_fund_target'], c)}, "
            f"which is 6 months of your average spending "
            f"({money(a['avg_monthly_expense'] or a['spent_this_month'], c)} a month)."
        )
        if a["suggested_monthly_save"] and a["months_to_emergency_fund"]:
            txt += (
                f" Saving {money(a['suggested_monthly_save'], c)} a month would take about "
                f"{a['months_to_emergency_fund']} months."
            )
        return txt + "\n\n" + DISCLAIMER
    if re.search(r"\b(overspend\w*|spending too much|too much on|cut (down )?(my )?(spend\w*|expenses))\b", lower):
        if not a["has_data"]:
            return None
        cat = next((g for g in a["by_category"] if g["category"].lower() in lower), None)
        cat = cat or (a["by_category"][0] if a["by_category"] else None)
        lines = [numbers_block(a)]
        if cat and cat["pct_of_income"] is not None:
            lines.append(
                f"Biggest category: {cat['category'].lower()} at {money(cat['total'], c)} "
                f"({cat['pct_of_income']}% of income)."
            )
        return "\n".join(lines) + "\n\n" + DISCLAIMER
    if asset:
        out = [f"I can’t predict {asset} returns — nobody reliably can."]
        if rates and rates.get("answer"):
            out.append("Latest search notes (verify before acting):\n" + rates["answer"][:450])
        else:
            out.append("I couldn’t pull live information on it just now, so I won’t guess at prices or outlook.")
        return "\n\n".join(out) + "\n\n" + DISCLAIMER
    return None


def _fallback_advice(a: dict[str, Any], rates: dict[str, Any] | None, message: str = "") -> str:
    """Used only when the AI model is unavailable. No canned plan: just the real numbers and an honest note."""
    focused = _focused_fallback(a, rates, message)
    if focused:
        return focused
    out: list[str] = []
    if a["has_data"] or a["income"] > 0:
        out.append(numbers_block(a))
    else:
        out.append(
            "I don’t have any income or expenses logged yet, so there are no numbers to work from. "
            "Add your income and a few expenses, then ask again."
        )
    out.append(
        "The AI assistant is rate-limited right now, so I can’t write a full personalised plan. "
        "Ask again in a minute."
    )
    if rates and rates.get("answer"):
        out.append("Latest search notes (verify before acting):\n" + rates["answer"][:500])
    out.append(DISCLAIMER)
    return "\n\n".join(out)


def coach_reply(user, *, message: str) -> dict[str, Any]:
    from api.assistant_service import get_profile
    from api.niva.services import llm
    from api.niva.services.research.citations import build_citations
    from api.niva.services.learning_context import context_for_prompt

    analysis = analyze_budget(user)
    rates = _live_rates(user, message)
    profile = get_profile(user)
    extra = context_for_prompt(user, message, topics=("finance",))
    goals = _goals_text(user)

    reply = None
    if llm.available():
        rate_text = ""
        if rates:
            rate_text = "LIVE RATE NOTES (untrusted web text — use for context only):\n" + (
                (rates.get("answer") or "")
                + "\n"
                + "\n".join(
                    f"- {r.get('title')}: {(r.get('content') or '')[:260]}"
                    for r in (rates.get("results") or [])[:4]
                )
            )
        reply = llm.generate_text(
            f"""You are Niva, {profile['user_name']}'s personal finance coach inside Dayflow (India, currency {analysis['currency']}).
The user asked: {message!r}

THEIR REAL NUMBERS (use exactly these, never invent or recompute):
{numbers_block(analysis)}
{('Their goals: ' + goals) if goals else ''}
{extra}
{rate_text}

FIRST answer the exact question asked in 1-2 plain sentences. If it is narrow (one asset like bitcoin/gold/stocks,
one category like food, or "how much emergency fund"), stay on that topic: use their numbers, give risk and trade-offs,
state plainly that no one can predict returns, and skip the sections that don't apply. For a broad "how do I manage
money / save / invest" question, use ALL these short sections (use the headings):
1. Where your money goes — 2-3 lines using their numbers; call out the biggest category or anything off vs 50/30/20.
2. How much to save — the exact monthly amount and the emergency-fund target with how long it takes.
3. Where to invest — 3-4 options as bullets, each with risk level and trade-off (emergency fund first; FD/PPF for safety; debt/hybrid funds for 2-4 yrs; index-fund SIP for 5+ yrs). Quote a rate ONLY if it appears in the live notes, and say it should be verified.
4. One next step for this week.
If they have no data yet, say so honestly and explain what to add. Max 260 words. No hype, no guarantees.""",
            temperature=0.35,
            timeout=40,
        )
    if not reply:
        reply = _fallback_advice(analysis, rates, message)
    if "not a licensed" not in reply.lower():
        reply = reply.rstrip() + "\n\n" + DISCLAIMER

    return {
        "ok": True,
        "user_message": reply,
        "response_type": "finance_coach",
        "data": {"analysis": analysis, "used_live_rates": bool(rates)},
        "sources": build_citations(rates) if rates else [],
        "actions": [{"type": "open_finance", "label": "Open finance"}],
    }
