"""Behaviour insights computed from the user's own data (plain Python, no LLM, no pandas).

Run by the Sync button and the nightly job. Results are stored in ``NivaInsight``
and the top few are fed into Niva's prompts so she can say things like
"you usually miss Friday deadlines" without being told.
"""

from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import timedelta
from typing import Any

from django.db.models import Sum
from django.utils import timezone

from api.models import NivaInsight, Task, TaskStatus, Transaction
from api.niva.services.finance import EXPENSE_TYPES, get_currency, money

WEEKDAY_NAMES = [
    "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday",
]
MIN_WEEKDAY_SAMPLE = 3
MAX_STORED = 12


def _ins(kind: str, text: str, importance: int = 5, **data: Any) -> dict[str, Any]:
    return {"kind": kind, "text": text[:400], "importance": importance, "data": data}


# ── spending ───────────────────────────────────────────────────────────────


def _spend_insights(user) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    now = timezone.localtime()
    cur = get_currency(user)

    start_30 = now - timedelta(days=30)
    start_120 = now - timedelta(days=120)
    qs = Transaction.objects.filter(user=user, type__in=EXPENSE_TYPES)

    recent = {
        r["category"] or "OTHER": float(r["t"] or 0)
        for r in qs.filter(date__gte=start_30, date__lte=now)
        .values("category")
        .annotate(t=Sum("amount"))
    }
    prior_raw = {
        r["category"] or "OTHER": float(r["t"] or 0)
        for r in qs.filter(date__gte=start_120, date__lt=start_30)
        .values("category")
        .annotate(t=Sum("amount"))
    }
    prior = {k: v / 3.0 for k, v in prior_raw.items()}  # ≈ 30-day average

    total_recent = sum(recent.values())
    if total_recent > 0:
        top_cat, top_val = max(recent.items(), key=lambda kv: kv[1])
        share = top_val / total_recent * 100
        if share >= 40 and len(recent) > 1:
            out.append(
                _ins(
                    "spend.concentration",
                    f"{top_cat.title()} is {share:.0f}% of your spending in the last 30 days "
                    f"({money(top_val, cur)}).",
                    6,
                    category=top_cat,
                    pct=round(share, 1),
                )
            )

    for cat, val in sorted(recent.items(), key=lambda kv: -kv[1]):
        base = prior.get(cat, 0.0)
        if base > 0 and val >= base * 1.3 and (val - base) >= 500:
            pct = (val / base - 1) * 100
            out.append(
                _ins(
                    "spend.rising",
                    f"{cat.title()} spending is up {pct:.0f}% — {money(val, cur)} in the last "
                    f"30 days vs about {money(base, cur)} you usually spend.",
                    8,
                    category=cat,
                    now=val,
                    usual=round(base, 2),
                    pct=round(pct, 1),
                )
            )

    # Month-end projection vs income
    from api.niva.services.finance_coach import analyze_budget

    a = analyze_budget(user)
    if a["projected_month_spend"] and a["income"] > 0 and a["day_of_month"] >= 7:
        proj, inc = a["projected_month_spend"], a["income"]
        if proj > inc:
            out.append(
                _ins(
                    "spend.projection",
                    f"At your current pace you’ll spend about {money(proj, cur)} this month "
                    f"— more than your income of {money(inc, cur)}.",
                    9,
                    projected=proj,
                    income=inc,
                )
            )
        elif proj > inc * 0.8:
            out.append(
                _ins(
                    "spend.projection",
                    f"You’re on track to spend about {money(proj, cur)} this month "
                    f"({proj / inc * 100:.0f}% of income), leaving little to save.",
                    7,
                    projected=proj,
                    income=inc,
                )
            )
    return out


# ── tasks / behaviour ──────────────────────────────────────────────────────


def _task_insights(user) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    now = timezone.now()
    since = now - timedelta(days=90)

    due_tasks = list(
        Task.objects.filter(user=user, due_date__isnull=False, due_date__gte=since, due_date__lte=now)
    )
    by_day: dict[int, list[bool]] = defaultdict(list)
    for t in due_tasks:
        on_time = (
            t.status == TaskStatus.DONE
            and t.completed_at is not None
            and t.completed_at <= t.due_date + timedelta(hours=24)
        )
        by_day[timezone.localtime(t.due_date).weekday()].append(on_time)

    rates = {
        d: (sum(v) / len(v), len(v), sum(v))
        for d, v in by_day.items()
        if len(v) >= MIN_WEEKDAY_SAMPLE
    }
    for d, (rate, n, ok) in sorted(rates.items(), key=lambda kv: kv[1][0]):
        if rate <= 0.5:
            out.append(
                _ins(
                    "task.weekday_miss",
                    f"You usually miss {WEEKDAY_NAMES[d]} deadlines — only {ok} of {n} tasks "
                    f"due that day were finished on time.",
                    9,
                    weekday=d,
                    on_time=ok,
                    total=n,
                )
            )
            break
    if rates:
        best_d, (best_rate, n, ok) = max(rates.items(), key=lambda kv: kv[1][0])
        if best_rate >= 0.8:
            out.append(
                _ins(
                    "task.weekday_best",
                    f"{WEEKDAY_NAMES[best_d]} is your strongest day — {ok} of {n} due tasks done on time.",
                    5,
                    weekday=best_d,
                )
            )

    done = list(
        Task.objects.filter(
            user=user, status=TaskStatus.DONE, completed_at__isnull=False, completed_at__gte=since
        )
    )
    delays = [
        (t.completed_at - t.created_at).total_seconds() / 86400
        for t in done
        if t.completed_at and t.created_at and t.completed_at >= t.created_at
    ]
    if len(delays) >= 3:
        med = statistics.median(delays)
        avg = sum(delays) / len(delays)
        out.append(
            _ins(
                "task.delay",
                f"You usually finish a task about {med:.1f} days after you create it "
                f"(average {avg:.1f} days, across {len(delays)} tasks).",
                6,
                median_days=round(med, 2),
                avg_days=round(avg, 2),
                n=len(delays),
            )
        )

    recent_created = Task.objects.filter(user=user, created_at__gte=now - timedelta(days=30)).count()
    recent_done = Task.objects.filter(
        user=user, status=TaskStatus.DONE, created_at__gte=now - timedelta(days=30)
    ).count()
    if recent_created >= 5:
        rate = recent_done / recent_created * 100
        out.append(
            _ins(
                "task.completion_rate",
                f"You finished {recent_done} of the {recent_created} tasks you created in the last "
                f"30 days ({rate:.0f}%).",
                6 if rate >= 50 else 8,
                done=recent_done,
                created=recent_created,
                pct=round(rate, 1),
            )
        )

    overdue = Task.objects.filter(user=user, due_date__lt=now).exclude(status=TaskStatus.DONE).count()
    if overdue >= 3:
        out.append(
            _ins("task.overdue", f"{overdue} tasks are overdue right now.", 8, count=overdue)
        )

    # Prediction: how much of next week's load will land on time
    all_rates = [x for v in by_day.values() for x in v]
    upcoming = list(
        Task.objects.filter(
            user=user, due_date__gt=now, due_date__lte=now + timedelta(days=7)
        )
        .exclude(status=TaskStatus.DONE)
        .order_by("due_date")
    )
    if len(all_rates) >= 5 and len(upcoming) >= 2:
        rate = sum(all_rates) / len(all_rates)
        expected = round(len(upcoming) * rate)

        def _day_rate(t: Task) -> float | None:
            v = by_day.get(timezone.localtime(t.due_date).weekday())
            return (sum(v) / len(v)) if v and len(v) >= MIN_WEEKDAY_SAMPLE else None

        risky = [t for t in upcoming if (_day_rate(t) is not None and _day_rate(t) <= 0.5)]
        text = (
            f"Prediction: you have {len(upcoming)} tasks due in the next 7 days; at your usual "
            f"{rate * 100:.0f}% on-time rate expect about {expected} to land on time."
        )
        if risky:
            text += f" Start “{risky[0].title[:50]}” early — that day is usually a miss."
        out.append(
            _ins("task.prediction", text, 8, upcoming=len(upcoming), expected=expected)
        )
    return out


# ── public API ─────────────────────────────────────────────────────────────


def compute_insights(user) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for fn in (_spend_insights, _task_insights):
        try:
            items.extend(fn(user))
        except Exception:  # one bad analyzer must never break sync
            continue
    items.sort(key=lambda i: -i["importance"])
    return items[:MAX_STORED]


def refresh_insights(user) -> list[NivaInsight]:
    items = compute_insights(user)
    NivaInsight.objects.filter(user=user).delete()
    return NivaInsight.objects.bulk_create(
        [
            NivaInsight(
                user=user,
                kind=i["kind"],
                text=i["text"],
                data=i["data"],
                importance=i["importance"],
            )
            for i in items
        ]
    )


def latest_insights(user, n: int = 5) -> list[NivaInsight]:
    return list(NivaInsight.objects.filter(user=user).order_by("-importance", "-created_at")[:n])


def insights_text(user, n: int = 5) -> str:
    rows = latest_insights(user, n)
    if not rows:
        return ""
    return "\n".join(f"- {r.text}" for r in rows)


def serialize(row: NivaInsight) -> dict[str, Any]:
    return {
        "id": row.id,
        "kind": row.kind,
        "text": row.text,
        "importance": row.importance,
        "data": row.data,
        "createdAt": timezone.localtime(row.created_at).isoformat(),
    }
