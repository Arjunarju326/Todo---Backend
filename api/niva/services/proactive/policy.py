"""Proactive nudge policy engine: opt-in, quiet hours, caps, cooldowns, fatigue & feedback."""

from __future__ import annotations

import os
from datetime import timedelta
from typing import Any

from django.utils import timezone

from api.niva.services.proactive.triggers import NudgeCandidate, evaluate_triggers


def _daily_cap() -> int:
    try:
        return max(1, int(os.getenv("NIVA_NUDGES_PER_DAY", "4")))
    except ValueError:
        return 4


def in_quiet_hours(user, now=None) -> bool:
    from api.models import NivaCompanionSettings

    now = now or timezone.localtime()
    s = NivaCompanionSettings.objects.filter(user=user).first()
    if not s or not s.quiet_hours_start or not s.quiet_hours_end:
        return False
    t = now.time()
    if s.quiet_hours_start <= s.quiet_hours_end:
        return s.quiet_hours_start <= t <= s.quiet_hours_end
    return t >= s.quiet_hours_start or t <= s.quiet_hours_end


def fatigue_mode(user) -> bool:
    """True when the last 3 delivered nudges were dismissed."""
    from api.models import NivaNudge

    recent = list(
        NivaNudge.objects.filter(user=user, status__in=["sent", "opened", "acted", "dismissed"])
        .order_by("-created_at")
        .values_list("status", flat=True)[:3]
    )
    return len(recent) == 3 and all(s == "dismissed" for s in recent)


def should_send(user, nudge: NudgeCandidate, now=None) -> tuple[bool, str]:
    """Evaluate all 8 policy rules in order."""
    from api.models import NivaCompanionSettings, NivaNudge, NivaTrace, NivaTriggerState

    from api.niva.flags import safe_mode

    if safe_mode():
        return False, "safe_mode"
    now = now or timezone.localtime()
    settings_obj = NivaCompanionSettings.objects.filter(user=user).first()
    if settings_obj and not settings_obj.proactive_enabled:
        return False, "proactive_disabled"

    # 1. Trigger-level opt-in
    tstate = NivaTriggerState.objects.filter(user=user, trigger_id=nudge.trigger_id).first()
    if tstate and tstate.mode == "off":
        return False, "opted_out"

    # 2. Quiet hours (unless urgent)
    if in_quiet_hours(user, now) and nudge.priority != "urgent":
        return False, "quiet_hours"

    # 3. Daily cap (halved in fatigue mode)
    cap = _daily_cap()
    fatigue = fatigue_mode(user)
    if fatigue:
        cap = max(1, cap // 2)
    start_day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    sent_today = NivaNudge.objects.filter(
        user=user, status__in=["sent", "opened", "acted", "dismissed"], sent_at__gte=start_day
    ).count()
    if sent_today >= cap:
        return False, "daily_cap"

    # 4. Cooldown per trigger / dedupe_key
    cooldown_since = now - timedelta(hours=max(1, nudge.cooldown_hours))
    if NivaNudge.objects.filter(
        user=user,
        dedupe_key=nudge.dedupe_key,
        status__in=["sent", "opened", "acted", "dismissed", "snoozed"],
        created_at__gte=cooldown_since,
    ).exists():
        return False, "cooldown"

    # 5. Dedupe against recent chat
    if nudge.topic:
        recent_chat = NivaTrace.objects.filter(
            user=user, created_at__gte=now - timedelta(minutes=60), message_preview__icontains=nudge.topic[:30]
        ).exists()
        if recent_chat:
            return False, "already_discussed"

    # 6. Fatigue priority gate
    if fatigue and nudge.priority not in ("high", "urgent"):
        return False, "fatigue"

    return True, "ok"


def dispatch_proactive_nudges(user, *, channel: str = "in_app") -> list[dict[str, Any]]:
    """Evaluate triggers, apply policy, compose, and persist ``NivaNudge`` rows."""
    from api.models import NivaNudge, NivaTriggerState
    from api.niva.services.proactive.composer import compose_nudge

    now = timezone.localtime()
    candidates = evaluate_triggers(user)
    priority_order = {"urgent": 4, "high": 3, "normal": 2, "low": 1}
    candidates.sort(key=lambda c: priority_order.get(c.priority, 1), reverse=True)

    delivered: list[dict[str, Any]] = []
    sent_one = False
    for cand in candidates:
        ok, reason = should_send(user, cand, now=now)
        if not ok:
            NivaNudge.objects.create(
                user=user,
                trigger_id=cand.trigger_id,
                category=cand.category,
                dedupe_key=cand.dedupe_key,
                priority=cand.priority,
                title=cand.title,
                body=cand.body,
                payload=cand.payload,
                status="suppressed",
                suppression_reason=reason,
                channel=channel,
            )
            continue

        text = compose_nudge(cand, channel=channel)
        if not sent_one:
            row = NivaNudge.objects.create(
                user=user,
                trigger_id=cand.trigger_id,
                category=cand.category,
                dedupe_key=cand.dedupe_key,
                priority=cand.priority,
                title=cand.title,
                body=text,
                payload=cand.payload,
                status="sent",
                channel=channel,
                sent_at=now,
            )
            NivaTriggerState.objects.update_or_create(
                user=user,
                trigger_id=cand.trigger_id,
                defaults={"last_fired_at": now},
            )
            delivered.append({"id": row.id, "trigger_id": row.trigger_id, "body": row.body})
            sent_one = True
            try:
                from api.niva.services.proactive.delivery import push_to_channels

                push_to_channels(
                    user,
                    text,
                    kind=cand.trigger_id,
                    sensitive=cand.sensitive or cand.category in ("finance", "money", "health"),
                    dedupe_key=f"nudge:{cand.dedupe_key}",
                    now=now,
                )
            except Exception:
                pass
        else:
            # Importance ranking: bundle remaining valid candidates into digest queue
            NivaNudge.objects.create(
                user=user,
                trigger_id=cand.trigger_id,
                category=cand.category,
                dedupe_key=cand.dedupe_key,
                priority=cand.priority,
                title=cand.title,
                body=text,
                payload=cand.payload,
                status="queued",
                channel=channel,
            )
    return delivered


def record_nudge_feedback(user, nudge_id: int, *, action: str) -> dict[str, Any]:
    """Handle helpful | not_helpful | too_often | snooze | acted | dismiss."""
    from api.models import NivaNudge, NivaTriggerState

    row = NivaNudge.objects.filter(user=user, id=nudge_id).first()
    if not row:
        return {"ok": False, "error": "Nudge not found."}

    act = (action or "").strip().lower()
    row.feedback = act[:24]
    if act == "snooze":
        row.status = "snoozed"
        row.snooze_until = timezone.now() + timedelta(hours=1)
    elif act in ("not_helpful", "too_often", "dismiss", "dismissed"):
        row.status = "dismissed"
    elif act in ("helpful", "acted"):
        row.status = "acted"
    row.save()

    state, _ = NivaTriggerState.objects.get_or_create(user=user, trigger_id=row.trigger_id)
    disabled_msg = ""
    if act == "helpful":
        state.weight = min(2.0, round(state.weight + 0.15, 2))
    elif act == "not_helpful":
        state.weight = max(0.2, round(state.weight - 0.15, 2))
    elif act == "too_often":
        state.too_often_count += 1
        state.weight = max(0.2, round(state.weight - 0.25, 2))
        if state.too_often_count >= 3:
            state.mode = "off"
            disabled_msg = f"Turned off {row.trigger_id.replace('_', ' ')} nudges after 3 'too often' ratings."
    state.save()
    return {"ok": True, "status": row.status, "trigger_mode": state.mode, "message": disabled_msg}
