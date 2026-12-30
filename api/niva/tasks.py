"""Proactive companion jobs.

Uses Celery when available; otherwise functions can be invoked via
`python manage.py niva_proactive` or a cron hitting the same helpers.
"""

from __future__ import annotations

from datetime import datetime

from django.utils import timezone

from api.niva.services.proactive.delivery import push_to_channels


def _in_quiet_hours(settings_obj, now) -> bool:
    start = settings_obj.quiet_hours_start
    end = settings_obj.quiet_hours_end
    if not start or not end:
        return False
    t = now.time()
    if start <= end:
        return start <= t <= end
    return t >= start or t <= end


def _profile(user):
    try:
        from api.assistant_service import get_profile

        return get_profile(user)
    except Exception:
        return {"user_name": "there"}


def run_morning_briefings() -> dict:
    from api.models import NivaCompanionSettings
    from api.niva.services.companion import build_morning_checkin

    now = timezone.localtime()
    sent = 0
    skipped = 0
    for s in NivaCompanionSettings.objects.filter(
        morning_briefing_enabled=True, proactive_enabled=True
    ).select_related("user"):
        if _in_quiet_hours(s, now):
            skipped += 1
            continue
        if s.morning_briefing_time:
            target = datetime.combine(now.date(), s.morning_briefing_time)
            if abs((now.replace(tzinfo=None) - target).total_seconds()) > 15 * 60:
                continue
        try:
            payload = build_morning_checkin(s.user, profile=_profile(s.user))
            push_to_channels(s.user, payload.get("reply") or "", kind="morning", dedupe_key=f"morning:{now.date()}")
            # Also refresh classic briefing cache for Smrti popup
            try:
                from api.assistant_service import generate_briefing

                generate_briefing(force_refresh=True, user=s.user)
            except Exception:
                pass
            sent += 1
        except Exception:
            skipped += 1
    return {"sent": sent, "skipped": skipped}


def run_evening_reviews() -> dict:
    from api.models import NivaCompanionSettings
    from api.niva.services.companion import build_evening_checkin

    now = timezone.localtime()
    sent = 0
    for s in NivaCompanionSettings.objects.filter(
        evening_review_enabled=True, proactive_enabled=True
    ).select_related("user"):
        if _in_quiet_hours(s, now):
            continue
        if s.evening_review_time:
            target = datetime.combine(now.date(), s.evening_review_time)
            if abs((now.replace(tzinfo=None) - target).total_seconds()) > 15 * 60:
                continue
        try:
            payload = build_evening_checkin(s.user, profile=_profile(s.user))
            push_to_channels(s.user, payload.get("reply") or "", kind="evening", dedupe_key=f"evening:{now.date()}")
            sent += 1
        except Exception:
            pass
    return {"sent": sent}


def run_weekly_reviews() -> dict:
    from api.models import NivaCompanionSettings
    from api.niva.services.companion import build_weekly_review

    now = timezone.localtime()
    today = now.date()
    sent = 0
    skipped = 0
    for s in NivaCompanionSettings.objects.filter(
        weekly_review_enabled=True, proactive_enabled=True
    ).select_related("user"):
        if _in_quiet_hours(s, now):
            skipped += 1
            continue
        weekday = getattr(s, "weekly_review_weekday", 6)
        if now.weekday() != int(weekday or 6):
            continue
        if s.last_weekly_review_on == today:
            skipped += 1
            continue
        try:
            payload = build_weekly_review(s.user, profile=_profile(s.user))
            push_to_channels(s.user, payload.get("reply") or "", kind="weekly", dedupe_key=f"weekly:{today}")
            s.last_weekly_review_on = today
            s.save(update_fields=["last_weekly_review_on", "updated_at"])
            sent += 1
        except Exception:
            skipped += 1
    return {"sent": sent, "skipped": skipped}


def run_overdue_nudges() -> dict:
    from api.models import NivaCompanionSettings
    from api.niva.services.companion import overdue_nudge

    now = timezone.localtime()
    today = now.date()
    sent = 0
    skipped = 0
    for s in NivaCompanionSettings.objects.filter(
        overdue_nudge_enabled=True, proactive_enabled=True
    ).select_related("user"):
        if _in_quiet_hours(s, now):
            skipped += 1
            continue
        if s.last_overdue_nudge_on == today:
            skipped += 1
            continue
        try:
            payload = overdue_nudge(s.user, settings_obj=s, profile=_profile(s.user))
            if not payload:
                skipped += 1
                continue
            push_to_channels(s.user, payload.get("reply") or "", kind="overdue", dedupe_key=f"overdue:{today}")
            s.last_overdue_nudge_on = today
            s.save(update_fields=["last_overdue_nudge_on", "updated_at"])
            sent += 1
        except Exception:
            skipped += 1
    return {"sent": sent, "skipped": skipped}


def run_spend_alerts() -> dict:
    from api.models import NivaCompanionSettings
    from api.niva.services.companion import spend_alert

    now = timezone.localtime()
    today = now.date()
    sent = 0
    skipped = 0
    for s in NivaCompanionSettings.objects.filter(
        spend_alerts_enabled=True, proactive_enabled=True
    ).select_related("user"):
        if _in_quiet_hours(s, now):
            skipped += 1
            continue
        if s.last_spend_alert_on == today:
            skipped += 1
            continue
        try:
            payload = spend_alert(s.user, profile=_profile(s.user))
            if not payload:
                skipped += 1
                continue
            push_to_channels(
                s.user, payload.get("reply") or "", kind="spend", sensitive=True, dedupe_key=f"spend:{today}"
            )
            s.last_spend_alert_on = today
            s.save(update_fields=["last_spend_alert_on", "updated_at"])
            sent += 1
        except Exception:
            skipped += 1
    return {"sent": sent, "skipped": skipped}


def run_memory_consolidation() -> dict:
    from api.models import NivaCompanionSettings
    from api.niva.services.memory.updater import consolidate_user_memories

    total = {"expired": 0, "duplicates": 0}
    for s in NivaCompanionSettings.objects.select_related("user"):
        stats = consolidate_user_memories(s.user)
        total["expired"] += stats.get("expired", 0)
        total["duplicates"] += stats.get("duplicates", 0)
    return total


def run_activity_digests() -> dict:
    """Summarize yesterday's activity events into one digest line per user."""
    from api.niva.services.activity import run_daily_digests

    return run_daily_digests()


def _active_users(days: int = 30):
    from datetime import timedelta

    from django.contrib.auth import get_user_model

    from api.models import UserSettings

    cutoff = timezone.now() - timedelta(days=days)
    ids = UserSettings.objects.filter(last_activity_at__gte=cutoff).values_list(
        "user_id", flat=True
    )
    return get_user_model().objects.filter(id__in=[i for i in ids if i])


def decay_unused_memories(user, *, stale_days: int = 60) -> int:
    """Lower importance of auto-learned memories nobody has used for a while."""
    from datetime import timedelta

    from django.db.models import F, Q

    from api.models import AssistantMemory

    cutoff = timezone.now() - timedelta(days=stale_days)
    return (
        AssistantMemory.objects.filter(
            user=user, is_active=True, status="active", explicit=False, importance__gt=2
        )
        .filter(Q(last_accessed__lt=cutoff) | Q(last_accessed__isnull=True, created_at__lt=cutoff))
        .update(importance=F("importance") - 1)
    )


def run_nightly_learning() -> dict:
    """Nightly: rebuild insights, decay unused memories, merge duplicate memories."""
    from api.niva.services.insights import refresh_insights
    from api.niva.services.memory.updater import consolidate_user_memories

    users = decayed = insights = 0
    for u in _active_users():
        users += 1
        try:
            insights += len(refresh_insights(u))
            decayed += decay_unused_memories(u)
            consolidate_user_memories(u)
        except Exception:
            continue
    return {"users": users, "insights": insights, "memories_decayed": decayed}


def run_weekly_knowledge() -> dict:
    """Weekly: for each user's topics, search the web and store a short sourced summary."""
    from api.niva.services.knowledge import refresh_knowledge

    users = learned = 0
    for u in _active_users():
        users += 1
        try:
            learned += len(refresh_knowledge(u, max_topics=3)["learned"])
        except Exception:
            continue
    return {"users": users, "topics_learned": learned}


def run_weekly_reflections() -> dict:
    from api.niva.services.memory.reflection import run_weekly_reflection

    users = count = 0
    for u in _active_users():
        users += 1
        try:
            run_weekly_reflection(u)
            count += 1
        except Exception:
            continue
    return {"users": users, "reflections": count}


def run_proactive_v2() -> dict:
    from api.niva.flags import flag
    from api.niva.services.proactive.policy import dispatch_proactive_nudges

    if not flag("NIVA_PROACTIVE_V2"):
        return {"skipped": "flag_off"}
    users = sent = 0
    for u in _active_users():
        users += 1
        try:
            sent += len(dispatch_proactive_nudges(u))
        except Exception:
            continue
    return {"users": users, "sent": sent}


def run_housekeeping() -> dict:
    """Daily retention: old traces, expired link codes, audio cache."""
    import os
    from datetime import timedelta

    from api.models import NivaPendingAction, NivaTrace
    from api.niva.services.tts import purge_tts_cache

    try:
        days = max(1, int(os.getenv("NIVA_TRACE_RETENTION_DAYS", "30")))
    except ValueError:
        days = 30
    now = timezone.now()
    traces, _ = NivaTrace.objects.filter(created_at__lt=now - timedelta(days=days)).delete()
    codes, _ = NivaPendingAction.objects.filter(kind="channel_link", created_at__lt=now - timedelta(hours=1)).delete()
    return {"traces": traces, "link_codes": codes, "audio_files": purge_tts_cache()}


# Optional Celery bindings
try:
    from celery import shared_task

    @shared_task(bind=True, max_retries=3, default_retry_delay=20, name="niva.extract_facts", queue="extraction")
    def extract_facts_task(self, user_id: int, message: str, intent: str, source_message_id: str):
        from django.contrib.auth import get_user_model
        from api.niva.services.memory.extractor import extract_and_save
        from api.niva.services.queue import claim_once, record_failed_job

        if not claim_once(f"extract:{user_id}:{source_message_id}", ttl=86400):
            return "duplicate"
        try:
            u = get_user_model().objects.get(id=user_id)
            return extract_and_save(u, message, intent)
        except Exception as exc:
            if self.request.retries >= self.max_retries:
                record_failed_job(
                    task_name="niva.extract_facts",
                    queue="extraction",
                    user_id=user_id,
                    args=[user_id, message[:200], intent, source_message_id],
                    error=str(exc),
                    retries=self.request.retries,
                )
                return "failed_dead_letter"
            raise self.retry(exc=exc, countdown=(2 ** self.request.retries) * 15)

    @shared_task(bind=True, max_retries=2, name="niva.deep_research", queue="research")
    def deep_research_task(self, user_id: int, query: str, depth: str = "deep", report_id: int | None = None):
        from django.contrib.auth import get_user_model
        from api.niva.services.queue import record_failed_job
        from api.niva.services.research.pipeline import run_research

        try:
            u = get_user_model().objects.get(id=user_id)
            res = run_research(query, user=u, depth=depth, report_id=report_id)
            return {"ok": res.get("ok"), "report_id": (res.get("data") or {}).get("report_id")}
        except Exception as exc:
            if self.request.retries >= self.max_retries:
                record_failed_job(task_name="niva.deep_research", queue="research", user_id=user_id, error=str(exc))
                if report_id is not None:
                    from api.models import NivaResearchReport

                    NivaResearchReport.objects.filter(pk=report_id, user_id=user_id).update(status="failed")
                return {"ok": False}
            raise self.retry(exc=exc, countdown=30)

    @shared_task(name="niva.connector_sync", queue="sync")
    def connector_sync_task(user_id: int, provider: str):
        from django.contrib.auth import get_user_model
        from api.niva.services.connectors import CONNECTOR_REGISTRY

        u = get_user_model().objects.filter(id=user_id).first()
        conn = CONNECTOR_REGISTRY.get(provider)
        if not u or not conn:
            return {"ok": False}
        res = conn.sync(u)
        return {"ok": res.ok, "synced": res.synced_count, "error": res.error}

    @shared_task(name="niva.run_event_handler", queue="default")
    def run_event_handler_task(handler_path: str, user_id: int, event_type: str, payload: dict):
        import importlib

        mod_name, fn_name = handler_path.rsplit(".", 1)
        fn = getattr(importlib.import_module(mod_name), fn_name, None)
        if fn:
            return fn(user_id, payload)
        return None

    @shared_task(name="niva.proactive_evaluate", queue="proactive")
    def celery_proactive_evaluate():
        return run_proactive_v2()

    @shared_task(name="niva.weekly_reflection", queue="default")
    def celery_weekly_reflection():
        return run_weekly_reflections()

    @shared_task(name="niva.nightly_learning")
    def celery_nightly_learning():
        return run_nightly_learning()

    @shared_task(name="niva.weekly_knowledge")
    def celery_weekly_knowledge():
        return run_weekly_knowledge()

    @shared_task(name="niva.morning_briefings")
    def celery_morning_briefings():
        return run_morning_briefings()

    @shared_task(name="niva.evening_reviews")
    def celery_evening_reviews():
        return run_evening_reviews()

    @shared_task(name="niva.consolidate_memories")
    def celery_consolidate_memories():
        return run_memory_consolidation()

    @shared_task(name="niva.activity_digests")
    def celery_activity_digests():
        return run_activity_digests()

    @shared_task(name="niva.weekly_reviews")
    def celery_weekly_reviews():
        return run_weekly_reviews()

    @shared_task(name="niva.overdue_nudges")
    def celery_overdue_nudges():
        return run_overdue_nudges()

    @shared_task(name="niva.spend_alerts")
    def celery_spend_alerts():
        return run_spend_alerts()

    @shared_task(name="niva.telegram_update", queue="chat")
    def telegram_update_task(update: dict):
        from api.niva.services.channels.telegram import TelegramChannel

        return {"ok": bool(TelegramChannel().process_update(update).get("ok"))}

    @shared_task(name="niva.housekeeping")
    def celery_housekeeping():
        return run_housekeeping()

except ImportError:
    extract_facts_task = None
    deep_research_task = None
    connector_sync_task = None
    run_event_handler_task = None
    telegram_update_task = None
