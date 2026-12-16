"""Canonical memory upsert / consolidate for Niva v2."""

from __future__ import annotations

import re
from typing import Any

from django.utils import timezone

from api.models import AssistantMemory


def _fingerprint(title: str, content: str) -> str:
    blob = f"{title} {content}".lower()
    blob = re.sub(r"[^a-z0-9]+", " ", blob)
    return re.sub(r"\s+", " ", blob).strip()


def upsert_canonical_memory(
    *,
    user,
    title: str,
    content: str,
    key: str = "",
    category: str = "general",
    tags: list[str] | None = None,
    importance: int = 5,
    confidence: float = 1.0,
    explicit: bool = True,
    source_message: str = "",
    expires_at=None,
    source_kind: str | None = None,
    sensitivity: str = "normal",
    evidence_ids: list[Any] | None = None,
    valid_from=None,
    valid_to=None,
    entity_ids: list[int] | None = None,
) -> tuple[AssistantMemory, str]:
    """Returns (memory, action) where action is ADD|UPDATE|IGNORE."""
    title = (title or "").strip()[:255]
    content = (content or "").strip()[:4000]
    key = (key or "").strip()[:150]
    tags = [str(t).strip()[:40] for t in (tags or []) if str(t).strip()][:8]
    if key and key not in tags:
        tags.append(key)

    if not title or not content:
        return None, "IGNORE"  # type: ignore

    now = timezone.now()
    resolved_source_kind = source_kind or ("user_explicit" if explicit else "user_implied")

    existing = None
    qs = AssistantMemory.objects.filter(user=user, is_active=True, status="active")
    if key:
        existing = qs.filter(key=key).first()
    if not existing:
        existing = qs.filter(title__iexact=title).first()
    if not existing:
        fp = _fingerprint(title, content)
        for m in qs[:80]:
            if _fingerprint(m.title, m.content) == fp:
                existing = m
                break

    if existing:
        same = (
            _fingerprint(existing.title, existing.content)
            == _fingerprint(title, content)
            and (existing.key or "") == key
        )
        if same:
            if entity_ids:
                existing.entities.add(*entity_ids)
            return existing, "IGNORE"
        # Supersede near-duplicates with same key and close valid_to
        if key:
            for other in qs.filter(key=key).exclude(id=existing.id):
                other.status = "superseded"
                other.is_active = False
                other.valid_to = other.valid_to or now
                other.save(update_fields=["status", "is_active", "valid_to", "updated_at"])
                _publish_mem_event("memory.superseded", user, other)
        existing.title = title
        existing.content = content
        existing.tags = tags
        existing.category = category or existing.category
        existing.key = key or existing.key
        existing.importance = importance
        existing.confidence = confidence
        existing.explicit = explicit
        existing.source_message = (source_message or "")[:2000]
        existing.source_kind = resolved_source_kind
        existing.sensitivity = sensitivity or existing.sensitivity
        if evidence_ids:
            existing.evidence_ids = list(dict.fromkeys(list(existing.evidence_ids or []) + list(evidence_ids)))[:30]
        existing.valid_from = valid_from or existing.valid_from or now
        existing.valid_to = valid_to
        existing.expires_at = expires_at
        existing.status = "active"
        existing.is_active = True
        existing.save()
        if entity_ids:
            existing.entities.add(*entity_ids)
        _reindex_memory(existing)
        _publish_mem_event("memory.saved", user, existing, action="UPDATE")
        return existing, "UPDATE"

    mem = AssistantMemory.objects.create(
        user=user,
        title=title,
        content=content,
        tags=tags,
        category=category,
        key=key,
        importance=importance,
        confidence=confidence,
        explicit=explicit,
        source_message=(source_message or "")[:2000],
        source_kind=resolved_source_kind,
        sensitivity=sensitivity or "normal",
        evidence_ids=list(evidence_ids or [])[:30],
        valid_from=valid_from or now,
        valid_to=valid_to,
        expires_at=expires_at,
        status="active",
        is_active=True,
    )
    if entity_ids:
        mem.entities.add(*entity_ids)
    _reindex_memory(mem)
    _publish_mem_event("memory.saved", user, mem, action="ADD")
    return mem, "ADD"


def _publish_mem_event(event_type: str, user, mem: AssistantMemory, *, action: str = "") -> None:
    try:
        from api.niva.services.events.bus import publish

        publish(
            event_type,
            getattr(user, "id", None),
            {"memory_id": mem.id, "category": mem.category, "key": mem.key, "action": action},
            dispatch_async=False,
        )
    except Exception:
        pass


def _reindex_memory(mem: AssistantMemory) -> None:
    try:
        from api.niva.services.rag.indexer import index_memory_document

        index_memory_document(mem, force_embed=True)
    except Exception:
        pass


def consolidate_user_memories(user) -> dict[str, int]:
    """Deactivate expired/duplicate memories."""
    now = timezone.now()
    expired = 0
    for m in AssistantMemory.objects.filter(user=user, is_active=True, expires_at__lt=now):
        m.is_active = False
        m.status = "archived"
        m.save(update_fields=["is_active", "status", "updated_at"])
        expired += 1

    dupes = 0
    seen: dict[str, AssistantMemory] = {}
    for m in AssistantMemory.objects.filter(user=user, is_active=True, status="active").order_by(
        "-updated_at"
    ):
        k = m.key or _fingerprint(m.title, m.content)
        if k in seen:
            m.is_active = False
            m.status = "superseded"
            m.save(update_fields=["is_active", "status", "updated_at"])
            dupes += 1
        else:
            seen[k] = m
    return {"expired": expired, "duplicates": dupes}
