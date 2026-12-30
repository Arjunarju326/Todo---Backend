"""Phase 8 personalization, transparency ("What I know about you"), trace explainability, export & full delete."""

from __future__ import annotations

from typing import Any

from django.db import transaction
from django.utils import timezone


def get_preferences(user) -> dict[str, Any]:
    from api.models import NivaPreferenceProfile

    defaults = {
        "reply_length": {"value": 0.5, "confidence": 0.5},
        "tone_warmth": {"value": 0.7, "confidence": 0.5},
        "research_detail": {"value": 0.6, "confidence": 0.5},
        "advisor_option_count": {"value": 4, "confidence": 0.5},
    }
    obj, _ = NivaPreferenceProfile.objects.get_or_create(user=user, defaults={"preferences": defaults})
    merged = dict(defaults)
    if isinstance(obj.preferences, dict):
        merged.update(obj.preferences)
    return merged


def update_preference_ema(user, key: str, sample: float, *, alpha: float = 0.25) -> dict[str, Any]:
    """Gradually shift preference using an exponential moving average (avoids flip-flopping)."""
    from api.models import NivaPreferenceProfile

    prefs = get_preferences(user)
    cur = prefs.get(key) if isinstance(prefs.get(key), dict) else {"value": 0.5, "confidence": 0.3}
    old_val = float(cur.get("value", 0.5))
    new_val = round((1.0 - alpha) * old_val + alpha * float(sample), 4)
    new_conf = round(min(1.0, float(cur.get("confidence", 0.3)) + 0.08), 3)
    prefs[key] = {"value": new_val, "confidence": new_conf, "updated_at": timezone.now().isoformat()}
    NivaPreferenceProfile.objects.update_or_create(user=user, defaults={"preferences": prefs})
    return prefs


def do_more_of_this(user, *, limit: int = 2) -> list[str]:
    """Return top positive-feedback examples as brief style hints."""
    from api.models import NivaFeedback

    rows = NivaFeedback.objects.filter(user=user, rating=1).order_by("-created_at")[:10]
    out: list[str] = []
    for r in rows:
        if r.reply:
            out.append(f"- User liked this style for “{r.user_message[:60]}”: “{r.reply[:140]}”")
        if len(out) >= limit:
            break
    return out


def knowledge_profile(user) -> dict[str, Any]:
    """Assemble the Phase 8 'What I know about you' transparency payload."""
    from api.models import AssistantMemory, NivaEntity, NivaInsight, NivaKnowledge, NivaOpenLoop

    mems = AssistantMemory.objects.filter(user=user, is_active=True, status="active").order_by(
        "category", "-importance"
    )[:100]
    grouped: dict[str, list[dict[str, Any]]] = {}
    for m in mems:
        grouped.setdefault(m.category, []).append(
            {
                "id": m.id,
                "title": m.title,
                "content": m.content,
                "sourceKind": m.source_kind,
                "sensitivity": m.sensitivity,
                "confidence": m.confidence,
                "importance": m.importance,
                "explicit": m.explicit,
                "evidenceIds": m.evidence_ids,
                "lastAccessed": timezone.localtime(m.last_accessed).isoformat() if m.last_accessed else None,
            }
        )
    entities = [
        {"id": e.id, "kind": e.kind, "name": e.name, "attributes": e.attributes, "sensitivity": e.sensitivity}
        for e in NivaEntity.objects.filter(user=user, is_active=True)[:50]
    ]
    insights = [{"id": i.id, "kind": i.kind, "text": i.text} for i in NivaInsight.objects.filter(user=user)[:12]]
    web_kb = [
        {"id": k.id, "topic": k.topic, "summary": k.summary, "sourceUrl": k.source_url}
        for k in NivaKnowledge.objects.filter(user=user)[:20]
    ]
    open_loops = [
        {"id": l.id, "kind": l.kind, "text": l.text, "status": l.status}
        for l in NivaOpenLoop.objects.filter(user=user, status="open")[:20]
    ]
    return {
        "memoriesByCategory": grouped,
        "entities": entities,
        "insights": insights,
        "knowledge": web_kb,
        "openLoops": open_loops,
        "preferences": get_preferences(user),
    }


def explain_trace(user, trace_id: str | int) -> dict[str, Any] | None:
    """'Why did you say that?' explanation from a user-owned ``NivaTrace``."""
    from api.models import NivaTrace

    qs = NivaTrace.objects.filter(user=user)
    row = qs.filter(id=trace_id).first() if str(trace_id).isdigit() else qs.filter(request_id=str(trace_id)).first()
    if not row:
        return None
    return {
        "requestId": row.request_id,
        "intent": row.primary_intent,
        "confidence": row.intent_confidence,
        "tools": row.tools,
        "memoryCount": row.memory_count,
        "searchCount": row.search_count,
        "routeKind": row.route_kind,
        "channel": row.channel,
        "promptVersion": row.prompt_version,
        "createdAt": timezone.localtime(row.created_at).isoformat(),
    }


def export_all_niva_data(user) -> dict[str, Any]:
    """Export all user-scoped Niva data as JSON."""
    from api.models import (
        AssistantMemory,
        ChannelIdentity,
        NivaAuditLog,
        NivaConnection,
        NivaConversation,
        NivaDecision,
        NivaFeedback,
        NivaNudge,
        NivaResearchReport,
        NivaWatch,
    )

    data = knowledge_profile(user)
    data["conversations"] = list(NivaConversation.objects.filter(user=user).values("id", "title", "created_at"))
    data["decisions"] = list(NivaDecision.objects.filter(user=user).values("id", "question", "chosen_option_id", "rationale"))
    data["researchReports"] = list(NivaResearchReport.objects.filter(user=user).values("id", "query", "depth", "overall_confidence"))
    data["watches"] = list(NivaWatch.objects.filter(user=user).values("id", "topic", "frequency", "is_active"))
    data["feedback"] = list(NivaFeedback.objects.filter(user=user).values("id", "rating", "reason_code", "correction"))
    data["nudges"] = list(NivaNudge.objects.filter(user=user).values("id", "trigger_id", "status", "body"))
    data["connections"] = list(NivaConnection.objects.filter(user=user).values("id", "provider", "status", "mode"))
    data["channels"] = list(ChannelIdentity.objects.filter(user=user).values("id", "channel", "display_hint", "is_active"))
    data["auditLogs"] = list(NivaAuditLog.objects.filter(user=user).values("id", "tool", "result_summary", "undone"))
    data["memoriesRawCount"] = AssistantMemory.objects.filter(user=user).count()
    return data


def niva_user_models() -> tuple:
    """Every user-owned Niva model, in delete order. A test fails if a new one is missing."""
    from api.models import (
        AssistantBrief,
        AssistantChunk,
        AssistantMemory,
        ChannelIdentity,
        ContactRef,
        ExternalEvent,
        ExternalMessageDigest,
        ExternalTransaction,
        HealthDaily,
        NivaActivityEvent,
        NivaAgentRun,
        NivaAuditLog,
        NivaCompanionSettings,
        NivaConnection,
        NivaConversation,
        NivaDailyPlan,
        NivaDecision,
        NivaEntity,
        NivaEvent,
        NivaFailedJob,
        NivaFeedback,
        NivaInsight,
        NivaKnowledge,
        NivaLearningSession,
        NivaNudge,
        NivaOpenLoop,
        NivaPendingAction,
        NivaPreferenceProfile,
        NivaReflection,
        NivaRelation,
        NivaResearchCache,
        NivaResearchReport,
        NivaSkillProgress,
        NivaTrace,
        NivaTriggerState,
        NivaUsageDaily,
        NivaVoiceSession,
        NivaWatch,
    )

    return (
        AssistantMemory,
        AssistantChunk,
        AssistantBrief,
        NivaConversation,
        NivaDailyPlan,
        NivaCompanionSettings,
        NivaSkillProgress,
        NivaLearningSession,
        NivaResearchCache,
        NivaTrace,
        NivaUsageDaily,
        NivaActivityEvent,
        NivaInsight,
        NivaKnowledge,
        NivaFeedback,
        NivaPendingAction,
        NivaEvent,
        NivaFailedJob,
        NivaRelation,
        NivaEntity,
        NivaOpenLoop,
        NivaAgentRun,
        NivaAuditLog,
        NivaResearchReport,
        NivaWatch,
        NivaDecision,
        NivaNudge,
        NivaTriggerState,
        ContactRef,
        ExternalEvent,
        ExternalMessageDigest,
        ExternalTransaction,
        HealthDaily,
        NivaConnection,
        ChannelIdentity,
        NivaVoiceSession,
        NivaPreferenceProfile,
        NivaReflection,
    )


def delete_all_niva_data(user) -> dict[str, int]:
    """Erase all Niva memories, chunks, entity graph, traces, connectors, channels, and logs for ``user``."""
    deleted: dict[str, int] = {}
    with transaction.atomic():
        for model in niva_user_models():
            cnt, _ = model.objects.filter(user=user).delete()
            if cnt:
                deleted[model.__name__] = cnt
    try:
        from api.niva.services.tts import delete_user_audio

        audio = delete_user_audio(user)
        if audio:
            deleted["audioFiles"] = audio
    except Exception:
        pass
    return deleted
