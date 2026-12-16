"""Ranked memory retrieval — hybrid RAG + keyword, relevance over dumps."""

from __future__ import annotations

import re
from typing import Any

from django.utils import timezone

from api.models import AssistantMemory


_QUERY_STOP = {
    "the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "is", "are", "was", "were",
    "be", "been", "being", "it", "this", "that", "with", "my", "me", "i", "we", "our", "you",
    "your", "by", "at", "do", "does", "did", "have", "has", "had", "what", "where", "when",
    "who", "whom", "whose", "why", "how", "which", "now", "here", "there", "tell", "know",
    "remember", "saved", "save", "am", "can", "could", "should", "would", "any", "still",
}

_TOPIC_KEY_MAP: tuple[tuple[re.Pattern[str], set[str], re.Pattern[str]], ...] = (
    (
        re.compile(r"\b(live|living|residence|city|hometown|address|stay|staying)\b", re.I),
        {"lives_in", "home"},
        re.compile(r"\b(liv(e|es|ing)|stays?|staying|city|address|home)\b", re.I),
    ),
    (
        re.compile(r"\b(work|working|company|employer|office|job|career|pani)\b", re.I),
        {"works_at", "job_title", "work"},
        re.compile(r"\b(work|works|working|job|company|employer|office|engineer|developer|role)\b", re.I),
    ),
    (
        re.compile(r"\b(name|called|nickname)\b", re.I),
        {"preferred_name", "full_name"},
        re.compile(r"\b(name|called)\b", re.I),
    ),
)


def meaningful_query_tokens(text: str) -> set[str]:
    return {
        t
        for t in re.split(r"\W+", (text or "").lower())
        if len(t) >= 2 and t not in _QUERY_STOP
    }


def is_question_query(query: str) -> bool:
    q = (query or "").strip()
    return q.endswith("?") or bool(
        re.match(r"^(?:what|where|when|who|why|how|which|do|does|did|is|are|can)\b", q, re.I)
    )


def has_relevance_match(query: str, memory: AssistantMemory) -> bool:
    """Require >= 1 meaningful token, canonical topic key, or explicit key match."""
    q = (query or "").strip().lower()
    if not q:
        return False
    m_key = (memory.key or "").lower()
    m_tags = {str(t).lower() for t in (memory.tags or [])}
    blob = f"{memory.title} {memory.content} {' '.join(m_tags)} {m_key}".lower()

    if m_key and m_key in q:
        return True

    # Specialize live/work/name topics so "Where do I live now?" does not match unrelated goals
    topic_checked = False
    for q_rx, keys, blob_rx in _TOPIC_KEY_MAP:
        if q_rx.search(q):
            topic_checked = True
            if m_key in keys or (m_tags & keys) or blob_rx.search(blob):
                return True

    q_tokens = meaningful_query_tokens(q)
    # Remove generic topic verb if it already failed topic_checked? Keep all meaningful tokens
    # while ensuring short 2-char stop/noise words don't match substrings.
    mem_tokens = meaningful_query_tokens(blob)
    if q_tokens & mem_tokens:
        if topic_checked and q_tokens <= {"live", "living", "work", "working"}:
            return False
        return True
    # Stem/prefix overlap for inflections like "birthdays"/"birthday", "lives"/"live"
    for qt in q_tokens:
        if len(qt) >= 4 and any(mt.startswith(qt[:4]) or qt.startswith(mt[:4]) for mt in mem_tokens if len(mt) >= 4):
            if topic_checked and qt in {"live", "living", "work", "working"}:
                continue
            return True
    return False


def _score(
    query: str,
    memory: AssistantMemory,
    *,
    wanted_categories: list[str] | None = None,
) -> float:
    q = (query or "").lower()
    blob = f"{memory.title} {memory.content} {' '.join(memory.tags or [])}".lower()
    relevance = 0.0
    if q and q in blob:
        relevance += 1.0
    tokens = meaningful_query_tokens(q)
    mem_tokens = meaningful_query_tokens(blob)
    hits = len(tokens & mem_tokens)
    if tokens:
        relevance += min(1.0, hits / max(1, len(tokens)))

    if wanted_categories and memory.category in wanted_categories:
        relevance = min(1.0, relevance + 0.25)
    if memory.key and memory.key.lower() in q:
        relevance = min(1.0, relevance + 0.35)
    for q_rx, keys, _ in _TOPIC_KEY_MAP:
        if q_rx.search(q) and ((memory.key or "").lower() in keys):
            relevance = min(1.0, relevance + 0.45)

    importance = min(1.0, max(0.0, (memory.importance or 5) / 10.0))
    confidence = min(1.0, max(0.0, float(memory.confidence or 1.0)))
    age_days = 0.0
    if memory.updated_at:
        age_days = max(0.0, (timezone.now() - memory.updated_at).total_seconds() / 86400.0)
    temporal = max(0.0, 1.0 - min(age_days, 90) / 90.0)
    explicit = 1.0 if memory.explicit else 0.4

    return (
        0.40 * relevance
        + 0.20 * importance
        + 0.15 * confidence
        + 0.15 * temporal
        + 0.10 * explicit
    )


def _keyword_rank(
    query: str,
    user=None,
    *,
    limit: int = 5,
    categories: list[str] | None = None,
    min_score: float = 0.35,
) -> list[AssistantMemory]:
    now = timezone.now()
    eff_min = max(min_score, 0.45) if is_question_query(query) else min_score
    qs = AssistantMemory.objects.filter(user=user, is_active=True, status="active")
    rows = list(qs[:100])
    scored: list[tuple[float, AssistantMemory]] = []
    for m in rows:
        if m.expires_at and m.expires_at < now:
            continue
        if not has_relevance_match(query, m):
            continue
        if categories and m.category not in categories and m.category != "general":
            s = _score(query, m, wanted_categories=categories)
            if s < 0.55:
                continue
        else:
            s = _score(query, m, wanted_categories=categories)
        if s >= eff_min:
            scored.append((s, m))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [m for _, m in scored[:limit]]


def _memories_from_rag_hits(hits, user) -> list[AssistantMemory]:
    """Map RAG MEMORY / LEARNING_NOTE chunks back to AssistantMemory rows."""
    ids: list[int] = []
    for h in hits:
        meta = h.chunk.metadata if isinstance(h.chunk.metadata, dict) else {}
        mid = meta.get("memory_id")
        if mid is None:
            sid = (h.chunk.source_id or "").split("#")[0]
            if sid.isdigit():
                mid = int(sid)
        if mid is not None:
            try:
                ids.append(int(mid))
            except (TypeError, ValueError):
                pass
    if not ids:
        return []
    by_id = {
        m.id: m
        for m in AssistantMemory.objects.filter(
            user=user, id__in=ids, is_active=True, status="active"
        )
    }
    out: list[AssistantMemory] = []
    seen = set()
    for mid in ids:
        if mid in seen:
            continue
        m = by_id.get(mid)
        if m:
            out.append(m)
            seen.add(mid)
    return out


def rank_and_retrieve(
    query: str,
    user=None,
    *,
    limit: int = 5,
    categories: list[str] | None = None,
    min_score: float = 0.35,
) -> list[AssistantMemory]:
    """
    Hybrid path: vector RAG chunks (top 3–5) merged with keyword memory rank.
    Prefer RAG hits when embeddings exist; always cap at `limit`.
    """
    limit = max(1, min(limit, 5))
    now = timezone.now()
    rag_memories: list[AssistantMemory] = []
    try:
        from api.niva.services.rag.retrieve import hybrid_retrieve
        from api.models import AssistantSourceType

        types = [
            AssistantSourceType.MEMORY,
            AssistantSourceType.LEARNING_NOTE,
            AssistantSourceType.NOTE,
            AssistantSourceType.JOURNAL,
        ]
        hits = hybrid_retrieve(
            query,
            user=user,
            limit=limit,
            source_types=types,
            min_score=0.16,
        )
        rag_memories = _memories_from_rag_hits(hits, user)
    except Exception:
        rag_memories = []

    keyword = _keyword_rank(
        query, user, limit=limit, categories=categories, min_score=min_score
    )

    merged: list[AssistantMemory] = []
    seen: set[int] = set()
    entity_boosted: list[AssistantMemory] = []
    try:
        from api.niva.flags import user_flag

        if user_flag(user, "NIVA_ENTITY_GRAPH"):
            from api.niva.services.memory.graph import context_for

            gctx = context_for(user, query)
            e_mids = gctx.get("memory_ids") or []
            if e_mids:
                entity_boosted = list(
                    AssistantMemory.objects.filter(
                        user=user, id__in=e_mids, is_active=True, status="active"
                    )
                )
    except Exception:
        entity_boosted = []

    for m in entity_boosted + rag_memories + keyword:
        if m.id in seen:
            continue
        if m.expires_at and m.expires_at < now:
            continue
        if m.valid_to and m.valid_to < now:
            continue
        if not has_relevance_match(query, m):
            continue
        merged.append(m)
        seen.add(m.id)
        if len(merged) >= limit:
            break

    for m in merged:
        try:
            m.last_accessed = now
            m.save(update_fields=["last_accessed"])
        except Exception:
            pass
    return merged


def memories_as_context(memories: list[AssistantMemory]) -> str:
    if not memories:
        return ""
    lines = [f"- [{m.category}:{m.key or 'fact'}] {m.title}: {m.content[:200]}" for m in memories]
    return "Relevant personal memories:\n" + "\n".join(lines)
