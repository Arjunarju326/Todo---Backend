"""Phase 5 proactive trigger catalog."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from django.utils import timezone


@dataclass
class NudgeCandidate:
    trigger_id: str
    category: str
    dedupe_key: str
    priority: str  # low | normal | high | urgent
    title: str
    body: str
    topic: str = ""
    cooldown_hours: int = 24
    sensitive: bool = False
    payload: dict[str, Any] = field(default_factory=dict)


def evaluate_triggers(user, event: dict[str, Any] | None = None) -> list[NudgeCandidate]:
    """Evaluate all proactive triggers for ``user`` and return candidate nudges."""
    del event
    if not user or not getattr(user, "is_authenticated", False):
        return []
    now = timezone.localtime()
    candidates: list[NudgeCandidate] = []

    try:
        from api.models import Bill, Habit, NivaEntity, NivaOpenLoop, NivaWatch, Task, TaskStatus

        # 1. Deadline at risk (due within 24h, not done)
        soon = now + timedelta(hours=24)
        at_risk = (
            Task.objects.filter(user=user, due_date__gte=now, due_date__lte=soon)
            .exclude(status=TaskStatus.DONE)
            .order_by("due_date")
            .first()
        )
        if at_risk:
            candidates.append(
                NudgeCandidate(
                    trigger_id="deadline_at_risk",
                    category="tasks",
                    dedupe_key=f"task_due:{at_risk.id}:{now.date()}",
                    priority="high",
                    title="Deadline coming up",
                    body=f"“{at_risk.title[:60]}” is due within 24 hours. Want to block time or move it?",
                    topic=at_risk.title[:60],
                    cooldown_hours=12,
                    payload={"task_id": at_risk.id},
                )
            )

        # 2. Exam countdown (task/event tagged exam within 7 days)
        exam_task = (
            Task.objects.filter(
                user=user,
                title__icontains="exam",
                due_date__gte=now,
                due_date__lte=now + timedelta(days=7),
            )
            .exclude(status=TaskStatus.DONE)
            .first()
        )
        if exam_task:
            days_left = max(0, (timezone.localtime(exam_task.due_date).date() - now.date()).days)
            candidates.append(
                NudgeCandidate(
                    trigger_id="exam_countdown",
                    category="learning",
                    dedupe_key=f"exam:{exam_task.id}:{now.date()}",
                    priority="high",
                    title="Exam countdown",
                    body=f"Your exam (“{exam_task.title[:45]}”) is in {days_left} day(s). Want a focused revision block?",
                    topic="exam",
                    cooldown_hours=24,
                    payload={"task_id": exam_task.id, "days_left": days_left},
                )
            )

        # 3. Bill upcoming (active bill expiring within remind_days_before)
        bill = None
        for b in Bill.objects.filter(user=user, is_active=True)[:25]:
            if 0 <= b.days_left <= max(3, b.remind_days_before):
                bill = b
                break
        if bill:
            candidates.append(
                NudgeCandidate(
                    trigger_id="bill_upcoming",
                    category="finance",
                    dedupe_key=f"bill:{bill.id}:{bill.expires_on}",
                    priority="high",
                    title="Upcoming bill",
                    body=f"“{bill.title[:45]}” renews/expires on {bill.expires_on.isoformat()}.",
                    topic=bill.title[:45],
                    cooldown_hours=24,
                    sensitive=True,
                    payload={"bill_id": bill.id},
                )
            )

        # 4. Habit streak risk (streak >= 5, evening >= 18:00, not completed today)
        if now.hour >= 18:
            habit = Habit.objects.filter(user=user, streak__gte=5).order_by("-streak").first()
            today_iso = now.date().isoformat()
            if habit and today_iso not in (habit.completed_dates or []):
                candidates.append(
                    NudgeCandidate(
                        trigger_id="habit_streak_risk",
                        category="habits",
                        dedupe_key=f"habit:{habit.id}:{now.date()}",
                        priority="normal",
                        title="Keep your streak going",
                        body=f"Don't break your {habit.streak}-day “{habit.name[:40]}” streak today.",
                        topic=habit.name[:40],
                        cooldown_hours=24,
                        payload={"habit_id": habit.id},
                    )
                )

        # 5. Open loop follow-up
        loop = (
            NivaOpenLoop.objects.filter(user=user, status="open")
            .filter(due_at__lte=now)
            .order_by("due_at")
            .first()
        )
        if loop:
            candidates.append(
                NudgeCandidate(
                    trigger_id="open_loop_followup",
                    category="followup",
                    dedupe_key=f"loop:{loop.id}:{now.date()}",
                    priority="normal",
                    title="Follow-up",
                    body=f"Still open: “{loop.text[:70]}”. Want to wrap it up or mark done?",
                    topic=loop.text[:60],
                    cooldown_hours=24,
                    payload={"open_loop_id": loop.id},
                )
            )

        # 6. Birthday / anniversary entity check (within 7 days)
        for ent in NivaEntity.objects.filter(user=user, kind="person", is_active=True)[:50]:
            bday = (ent.attributes or {}).get("birthday")
            if isinstance(bday, str) and len(bday) >= 5:
                mm_dd = bday[-5:]
                for d in range(8):
                    target = (now.date() + timedelta(days=d)).strftime("%m-%d")
                    if mm_dd == target:
                        candidates.append(
                            NudgeCandidate(
                                trigger_id="birthday_anniversary",
                                category="personal",
                                dedupe_key=f"bday:{ent.id}:{now.year}",
                                priority="normal",
                                title="Upcoming birthday",
                                body=f"{ent.name}'s birthday is in {d} day(s). Want gift or reminder ideas?",
                                topic=ent.name,
                                cooldown_hours=72,
                                sensitive=True,
                                payload={"entity_id": ent.id, "days": d},
                            )
                        )
                        break

        # 7. Watched research diff
        watch = (
            NivaWatch.objects.filter(user=user, is_active=True)
            .exclude(last_diff_summary="")
            .order_by("-last_checked_at")
            .first()
        )
        if watch:
            candidates.append(
                NudgeCandidate(
                    trigger_id="research_changed",
                    category="research",
                    dedupe_key=f"watch:{watch.id}:{watch.last_checked_at.date() if watch.last_checked_at else now.date()}",
                    priority="normal",
                    title="Watched topic updated",
                    body=f"New update on “{watch.topic[:50]}”: {watch.last_diff_summary[:90]}",
                    topic=watch.topic[:50],
                    cooldown_hours=24,
                    payload={"watch_id": watch.id},
                )
            )
    except Exception:
        pass

    return candidates
