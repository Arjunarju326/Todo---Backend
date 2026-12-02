"""Self-learning knowledge base.

Niva picks topics that matter to *this* user (their goals, skills, money situation),
searches the web, stores a short summary with its source in ``NivaKnowledge`` and
recalls it later on related questions. Web text is untrusted: it is stored and
quoted as reference only and can never trigger a write or an action.
"""

from __future__ import annotations

import logging
import re
from datetime import timedelta
from typing import Any

from django.utils import timezone

from api.models import (
    AssistantMemory,
    LearningGoal,
    NivaKnowledge,
    NivaSkillProgress,
    Transaction,
)

logger = logging.getLogger("niva.knowledge")

MAX_PER_USER = 60
REFRESH_AFTER_DAYS = 6
FINANCE_TOPIC = "personal finance: saving and investing in India"

_STOP = set(
    "the a an and or to of in on for is are was be it this that with my me i you your "
    "what how do does can could should would please niva about from at as by".split()
)


def _tokens(text: str) -> set[str]:
    return {
        w
        for w in re.findall(r"[a-z0-9]+", (text or "").lower())
        if len(w) > 2 and w not in _STOP
    }


def topics_for_user(user, limit: int = 4) -> list[str]:
    """Topics worth learning about for this user, most important first."""
    topics: list[str] = []

    def add(t: str) -> None:
        t = re.sub(r"\s+", " ", (t or "")).strip(" .")[:80]
        if len(t) >= 4 and t.lower() not in [x.lower() for x in topics]:
            topics.append(t)

    try:
        if Transaction.objects.filter(user=user).exists():
            add(FINANCE_TOPIC)
        for s in NivaSkillProgress.objects.filter(user=user).order_by("-updated_at")[:3]:
            add(s.skill)
        for g in LearningGoal.objects.filter(user=user, status="IN_PROGRESS")[:3]:
            add(g.title)
        for m in AssistantMemory.objects.filter(
            user=user, is_active=True, status="active", category__in=["goal", "learning"]
        ).order_by("-importance")[:3]:
            add(m.title)
    except Exception:
        pass
    return topics[:limit]


def _summarize(topic: str, web: dict[str, Any]) -> str:
    from api.niva.services import llm

    bits = []
    if web.get("answer"):
        bits.append(web["answer"][:1200])
    for r in (web.get("results") or [])[:4]:
        bits.append(f"{r.get('title')}: {(r.get('content') or '')[:300]}")
    text = None
    if llm.available():
        text = llm.generate_text(
            f"""Summarise what matters about {topic!r} for a person in India, in 3-4 plain sentences.
Use ONLY the notes below. No hype, no instructions to act, no URLs.

{chr(10).join(bits)}""",
            temperature=0.2,
            timeout=30,
        )
    if not text:
        text = (web.get("answer") or "").strip() or " ".join(
            (r.get("content") or "")[:200] for r in (web.get("results") or [])[:2]
        )
    return (text or "").strip()[:900]


def learn_topic(user, topic: str, *, force: bool = False) -> NivaKnowledge | None:
    """Search the web for ``topic`` and store/refresh a short summary."""
    from api.assistant_service import embed_query
    from api.niva.services.research.filtering import filter_results
    from api.niva.services.research.tavily import search

    existing = NivaKnowledge.objects.filter(user=user, topic__iexact=topic).first()
    if (
        existing
        and not force
        and existing.fetched_at > timezone.now() - timedelta(days=REFRESH_AFTER_DAYS)
    ):
        return existing

    web = filter_results(
        search(f"{topic} key facts latest guide", user=user, topic="general", max_results=5)
    )
    if not web or (not web.get("answer") and not web.get("results")):
        return existing
    summary = _summarize(topic, web)
    if not summary:
        return existing

    first = next((r for r in web.get("results") or [] if r.get("url")), {})
    emb = embed_query(f"{topic}. {summary}") or None
    obj, _ = NivaKnowledge.objects.update_or_create(
        user=user,
        topic=topic[:160],
        defaults={
            "summary": summary,
            "source_url": (first.get("url") or "")[:500],
            "source_title": (first.get("title") or "")[:200],
            "embedding": emb,
            "fetched_at": timezone.now(),
        },
    )
    # Cap the table: keep the freshest MAX_PER_USER rows.
    stale = list(
        NivaKnowledge.objects.filter(user=user)
        .order_by("-fetched_at")
        .values_list("id", flat=True)[MAX_PER_USER:]
    )
    if stale:
        NivaKnowledge.objects.filter(id__in=stale).delete()
    return obj


def refresh_knowledge(user, *, max_topics: int = 3, force: bool = False) -> dict[str, Any]:
    learned, skipped = [], []
    for topic in topics_for_user(user, limit=max_topics):
        try:
            k = learn_topic(user, topic, force=force)
        except Exception as exc:  # noqa: BLE001
            logger.warning("learn_topic failed (%s): %s", topic, exc)
            k = None
        (learned if k else skipped).append(topic)
    return {"learned": learned, "skipped": skipped}


def recall(user, query: str, limit: int = 2) -> list[NivaKnowledge]:
    rows = list(NivaKnowledge.objects.filter(user=user)[:MAX_PER_USER])
    if not rows or not (query or "").strip():
        return []
    q = _tokens(query)
    scored: list[tuple[float, NivaKnowledge]] = []
    for k in rows:
        overlap = len(q & _tokens(f"{k.topic} {k.summary}"))
        if overlap >= 2:
            scored.append((float(overlap), k))
    if scored:
        scored.sort(key=lambda x: -x[0])
        return [k for _, k in scored[:limit]]

    # No keyword hit — try semantic match if we have embeddings.
    if any(k.embedding for k in rows) and len(q) >= 3:
        from api.assistant_service import _cosine, embed_query

        qe = embed_query(query)
        if qe:
            sem = [
                (_cosine(qe, k.embedding), k)
                for k in rows
                if k.embedding
            ]
            sem = [(s, k) for s, k in sem if s >= 0.6]
            sem.sort(key=lambda x: -x[0])
            return [k for _, k in sem[:limit]]
    return []


def knowledge_text(user, query: str, limit: int = 2) -> str:
    rows = recall(user, query, limit)
    if not rows:
        return ""
    return "\n".join(
        f"- {k.topic}: {k.summary[:420]}"
        + (
            f" (source: {k.source_title + ' — ' if k.source_title else ''}{k.source_url})"
            if k.source_url
            else ""
        )
        for k in rows
    )


def serialize(k: NivaKnowledge) -> dict[str, Any]:
    return {
        "id": k.id,
        "topic": k.topic,
        "summary": k.summary,
        "sourceUrl": k.source_url,
        "sourceTitle": k.source_title,
        "fetchedAt": timezone.localtime(k.fetched_at).isoformat(),
    }
