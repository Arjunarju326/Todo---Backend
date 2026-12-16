"""Weekly reflection: synthesize 7-day events into evidence-backed lessons without overwriting explicit facts."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.utils import timezone


def run_weekly_reflection(user) -> dict[str, Any]:
    """Analyze the past 7 days of tasks, nudges, insights, and decisions into ``NivaReflection``."""
    from api.models import (
        AssistantMemory,
        NivaDecision,
        NivaInsight,
        NivaNudge,
        NivaOpenLoop,
        NivaReflection,
        Task,
        TaskStatus,
    )
    from api.niva.services.memory.updater import upsert_canonical_memory

    now = timezone.now()
    start = now - timedelta(days=7)

    done_tasks = list(Task.objects.filter(user=user, status=TaskStatus.DONE, completed_at__gte=start)[:30])
    missed_nudges = list(NivaNudge.objects.filter(user=user, status="dismissed", created_at__gte=start)[:20])
    insights = list(NivaInsight.objects.filter(user=user)[:6])
    decisions = list(NivaDecision.objects.filter(user=user, created_at__gte=start)[:10])

    lessons: list[dict[str, Any]] = []
    contradictions: list[dict[str, Any]] = []
    stale_ids: list[int] = []

    # Rule: never save a lesson from fewer than 3 supporting events.
    morning_done = [t for t in done_tasks if t.completed_at and timezone.localtime(t.completed_at).hour < 12]
    if len(morning_done) >= 3:
        ev = [f"task:{t.id}" for t in morning_done[:5]]
        lessons.append(
            {
                "text": f"Completed {len(morning_done)} tasks before noon this week.",
                "evidence": ev,
                "confidence": 0.75,
                "category": "routine",
            }
        )
        upsert_canonical_memory(
            user=user,
            title="Morning productivity pattern",
            content=lessons[-1]["text"],
            key="reflection_morning_focus",
            category="routine",
            tags=["reflection", "routine"],
            importance=4,
            confidence=0.75,
            explicit=False,
            source_kind="reflection",
            evidence_ids=ev,
        )

    if len(missed_nudges) >= 3:
        ev = [f"nudge:{n.id}" for n in missed_nudges[:5]]
        lessons.append(
            {
                "text": "Dismissed several nudges this week; keep notifications focused on high-priority items.",
                "evidence": ev,
                "confidence": 0.8,
                "category": "preference",
            }
        )

    # Identify stale auto-memories untouched for > 90 days
    stale_cutoff = now - timedelta(days=90)
    stale_ids = list(
        AssistantMemory.objects.filter(
            user=user, is_active=True, status="active", explicit=False, updated_at__lt=stale_cutoff
        ).values_list("id", flat=True)[:20]
    )

    # Flag contradictions with explicit memories rather than silently overwriting them
    for ins in insights:
        if "weekday_miss" in ins.kind:
            explicit_routine = AssistantMemory.objects.filter(
                user=user, is_active=True, status="active", explicit=True, category="routine"
            ).first()
            if explicit_routine:
                contradictions.append(
                    {
                        "old_memory_id": explicit_routine.id,
                        "new_evidence": ins.text,
                        "suggested_action": "ask_user",
                    }
                )
                NivaOpenLoop.objects.get_or_create(
                    user=user,
                    kind="followup",
                    status="open",
                    text=f"Confirm whether your routine changed ({ins.text[:180]})?",
                )

    ref = NivaReflection.objects.create(
        user=user,
        period_start=start.date(),
        period_end=now.date(),
        lessons=lessons,
        contradictions=contradictions,
        stale_memory_ids=stale_ids,
    )
    return {
        "ok": True,
        "reflection_id": ref.id,
        "lessons": lessons,
        "contradictions": contradictions,
        "stale_memory_ids": stale_ids,
        "decisions_reviewed": len(decisions),
    }
