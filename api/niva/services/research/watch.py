"""Watch topics: scheduled re-research that notifies only on material diffs."""

from __future__ import annotations

from typing import Any

from django.utils import timezone

MAX_WATCHES_PER_USER = 10


def research_watch_create(
    *,
    user,
    message: str = "",
    intent: dict[str, Any] | None = None,
    draft_task=None,
) -> dict[str, Any]:
    del draft_task
    from api.models import NivaWatch

    entities = (intent or {}).get("entities") or {}
    topic = str(entities.get("topic") or entities.get("query") or message or "").strip()[:300]
    freq = str(entities.get("frequency") or "weekly").lower()
    if freq not in ("daily", "weekly"):
        freq = "weekly"
    if not topic:
        return {"ok": False, "user_message": "Tell me which topic you want me to watch."}
    if NivaWatch.objects.filter(user=user, is_active=True).count() >= MAX_WATCHES_PER_USER:
        return {
            "ok": False,
            "user_message": f"You already have {MAX_WATCHES_PER_USER} active watched topics. Remove one first.",
        }
    watch, created = NivaWatch.objects.get_or_create(
        user=user,
        topic=topic,
        defaults={"frequency": freq, "is_active": True},
    )
    if not created and not watch.is_active:
        watch.is_active = True
        watch.frequency = freq
        watch.save(update_fields=["is_active", "frequency"])
    return {
        "ok": True,
        "tool": "research_watch_create",
        "response_type": "memory_confirmation",
        "user_message": f"Watching “{watch.topic}” ({watch.frequency}). I'll notify you when verified facts change.",
        "data": {"watch_id": watch.id, "topic": watch.topic, "frequency": watch.frequency},
        "undo": {"kind": "deactivate_watch", "id": watch.id},
    }


def diff_claims(old_claims: list[str], new_claims: list[str]) -> list[str]:
    old_set = {c.strip().lower() for c in old_claims if c and c.strip()}
    return [c for c in new_claims if c and c.strip().lower() not in old_set]


def run_watch(watch) -> dict[str, Any]:
    from api.models import NivaResearchClaim
    from api.niva.services.research.pipeline import run_research

    old_texts: list[str] = []
    if watch.last_report_id:
        old_texts = list(
            NivaResearchClaim.objects.filter(report_id=watch.last_report_id).values_list("claim", flat=True)
        )
    res = run_research(watch.topic, user=watch.user, depth="quick", fetch_pages=False)
    watch.last_checked_at = timezone.now()
    report_id = (res.get("data") or {}).get("report_id")
    if report_id:
        new_texts = list(NivaResearchClaim.objects.filter(report_id=report_id).values_list("claim", flat=True))
        added = diff_claims(old_texts, new_texts)
        watch.last_report_id = report_id
        watch.last_diff_summary = "; ".join(added[:3])[:500] if added else ""
        watch.save(update_fields=["last_checked_at", "last_report_id", "last_diff_summary"])
        return {"changed": bool(added), "diff": added[:3], "report_id": report_id}
    watch.save(update_fields=["last_checked_at"])
    return {"changed": False, "diff": []}
