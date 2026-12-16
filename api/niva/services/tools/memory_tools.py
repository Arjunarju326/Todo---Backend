from __future__ import annotations

import re
from typing import Any

from api.niva.services.memory.retriever import has_relevance_match, meaningful_query_tokens, rank_and_retrieve
from api.niva.services.memory.updater import upsert_canonical_memory


def memory_save(*, user, message: str, intent: dict[str, Any], draft_task=None) -> dict[str, Any]:
    from api.assistant_service import (
        _extract_memories_with_gemini,
        _parse_name_memory_specs,
        get_profile,
        _canonical_value_from_memory,
    )
    from api.niva.services.language import normalize_memory_text, normalize_to_english

    profile = get_profile(user)
    # Prefer English-normalized text so Manglish / Malayalam hit the same memory bank
    source_for_extract = intent.get("normalized_english_query") or normalize_to_english(message) or message
    specs = _parse_name_memory_specs(source_for_extract) or _extract_memories_with_gemini(
        source_for_extract, "", profile
    )
    saved = []
    actions = []
    for spec in specs:
        content = normalize_memory_text(spec.get("content") or "")
        title = normalize_memory_text(spec.get("title") or "Memory") or "Memory"
        mem, action = upsert_canonical_memory(
            user=user,
            title=title,
            content=content,
            key=spec.get("key") or "",
            category="profile" if "preferred_name" in (spec.get("tags") or []) else "general",
            tags=spec.get("tags") or [],
            source_message=message,
            explicit=True,
            importance=8 if spec.get("key") == "preferred_name" else 5,
        )
        if mem and action != "IGNORE":
            saved.append(mem)
            actions.append(action)
        elif mem and action == "IGNORE":
            saved.append(mem)

    if not saved:
        return {
            "ok": False,
            "user_message": "Tell me clearly what I should remember.",
            "response_type": "clarification",
            "memoriesSaved": [],
        }

    pref = next(
        (m for m in saved if "preferred_name" in [str(t).lower() for t in (m.tags or [])]),
        None,
    )
    if pref:
        nick = _canonical_value_from_memory(pref) or "that"
        reply = f"Got it — I’ll call you {nick}."
    elif len(saved) == 1:
        reply = f"Got it — remembered ({saved[0].title})."
    else:
        reply = f"Got it — remembered {len(saved)} things."

    return {
        "ok": True,
        "user_message": reply,
        "response_type": "memory_confirmation",
        "data": {"count": len(saved), "keys": [m.key for m in saved if m.key]},
        "memoriesSaved": [
            {"id": m.id, "title": m.title, "content": m.content, "tags": m.tags, "key": m.key}
            for m in saved
        ],
        "side_effects": [f"Saved memory #{m.id}: {m.title}" for m in saved],
        "undo": {"kind": "archive_memory", "id": saved[0].id} if saved else None,
    }


def _about_me(user) -> dict[str, Any]:
    """Everything Niva has learned: saved memories + patterns seen in the user's own data."""
    from api.models import AssistantMemory
    from api.niva.services.insights import insights_text

    rows = list(
        AssistantMemory.objects.filter(user=user, is_active=True)
        .order_by("-importance", "-updated_at")[:8]
    )
    parts: list[str] = []
    if rows:
        parts.append("Here’s what I’ve got saved about you:")
        for m in rows:
            fact = (m.content or m.title or "").strip().replace("\n", " ")
            if fact:
                parts.append(f"• {fact[:160]}")
    try:
        ins = insights_text(user)
        if ins:
            parts.append("\nAnd from your own tasks and money:")
            parts.append(ins.replace("- ", "• "))
    except Exception:
        pass
    if not parts:
        parts = [
            "I don’t know much about you yet. Tell me things like where you work or what you’re "
            "saving for, or hit Sync my data and I’ll learn from your tasks and money."
        ]
    return {
        "ok": True,
        "user_message": "\n".join(parts),
        "response_type": "text",
        "data": {"memories": len(rows)},
    }


def _split_memory_questions(query: str) -> list[str]:
    q = (query or "").strip()
    if not q:
        return []
    parts = [
        p.strip()
        for p in re.split(
            r"\s*(?:\?+\s*(?=\S)|;\s*|\band\s+(?=(?:what|where|when|who|why|how|which|do|does|is|are)\b))",
            q,
            flags=re.I,
        )
        if p and p.strip(" ?.")
    ]
    return parts if parts else [q]


def _format_hits(question: str, hits: list, _maybe_cleanup_memory, _natural_memory_answer) -> tuple[list[str], list[dict[str, Any]]]:
    answers: list[str] = []
    seen_answers: set[str] = set()
    used_meta: list[dict[str, Any]] = []
    for m in hits[:3]:
        _maybe_cleanup_memory(m)
        m.refresh_from_db()
        ans = _natural_memory_answer(question, m).strip()
        norm = re.sub(r"\W+", " ", ans.lower()).strip()
        if ans and norm not in seen_answers:
            seen_answers.add(norm)
            answers.append(ans)
            used_meta.append({"id": m.id, "title": m.title, "key": m.key})
    return answers, used_meta


def memory_search(*, user, message: str, intent: dict[str, Any], draft_task=None) -> dict[str, Any]:
    from api.assistant_service import _natural_memory_answer, _maybe_cleanup_memory
    from api.niva.services.rag.retrieve import hybrid_retrieve_as_dicts

    query = (
        (intent.get("entities") or {}).get("query")
        or intent.get("normalized_english_query")
        or message
    )
    if re.search(
        r"\bwhat (do|did) you (know|remember) about me\b|\beverything (you know )?about me\b|"
        r"\bwhat have i told you\b",
        message or "",
        re.I,
    ):
        return _about_me(user)

    parts = _split_memory_questions(message or query)
    if len(parts) > 1:
        part_replies: list[str] = []
        used_items: list[dict[str, Any]] = []
        seen_ids: set[int] = set()
        for sub_q in parts[:4]:
            sub_hits = rank_and_retrieve(sub_q, user=user, limit=3, min_score=0.35)
            fresh_hits = [m for m in sub_hits if m.id not in seen_ids] or sub_hits
            if fresh_hits:
                ans_list, meta = _format_hits(sub_q, fresh_hits[:1], _maybe_cleanup_memory, _natural_memory_answer)
                part_replies.extend(ans_list)
                for item in meta:
                    seen_ids.add(item["id"])
                    used_items.append(item)
            else:
                part_replies.append("I don't have that saved.")
        return {
            "ok": True,
            "user_message": " ".join(part_replies).strip() or "I don't have that saved yet.",
            "response_type": "text",
            "data": {"memories": used_items, "parts": len(parts)},
        }

    hits = rank_and_retrieve(query, user=user, limit=3, min_score=0.35)
    rag = []
    try:
        rag = hybrid_retrieve_as_dicts(query, user=user, limit=5)
    except Exception:
        rag = []

    if hits:
        answers, used_meta = _format_hits(message or query, hits[:3], _maybe_cleanup_memory, _natural_memory_answer)
        reply = " ".join(answers)
        return {
            "ok": True,
            "user_message": reply,
            "response_type": "text",
            "data": {
                "memory_id": hits[0].id,
                "title": hits[0].title,
                "memories": used_meta,
                "rag": rag[:3],
            },
        }

    q_tokens = meaningful_query_tokens(message or query)
    # Exclude stale conversation transcripts ("chat summary") from personal memory recall
    # so archived/forgotten facts never leak back from past chat logs.
    relevant_rag = [
        r for r in rag
        if str(r.get("source_type") or "").lower() != "summary"
        and not str(r.get("title") or "").lower().startswith("chat summary")
        and q_tokens
        and (q_tokens & meaningful_query_tokens(f"{r.get('title') or ''} {r.get('content') or ''}"))
    ]
    if relevant_rag:
        top = relevant_rag[0]
        snippet = (top.get("content") or "")[:280]
        title = top.get("title") or "note"
        reply = f"From your notes — “{title}”: {snippet}"
        return {
            "ok": True,
            "user_message": reply,
            "response_type": "text",
            "data": {"rag": relevant_rag[:3]},
        }

    return {
        "ok": True,
        "user_message": "I don’t have that saved yet. Say “remember this: …” and I’ll store it.",
        "response_type": "text",
        "data": {"memories": [], "rag": []},
    }


def memory_archive(*, user, message: str, intent: dict[str, Any], draft_task=None) -> dict[str, Any]:
    from api.assistant_service import archive_memories, find_forget_candidates

    candidates = find_forget_candidates(message, user=user)
    if not candidates:
        return {
            "ok": False,
            "user_message": "I couldn’t find a matching memory to forget.",
            "response_type": "text",
        }
    if len(candidates) > 1:
        options = "\n".join(f"{i + 1}. {m.title}: {m.content[:80]}" for i, m in enumerate(candidates[:5]))
        return {
            "ok": False,
            "user_message": f"I found multiple matching memories — which one should I forget?\n{options}",
            "response_type": "clarification",
            "data": {"candidates": [{"id": m.id, "title": m.title} for m in candidates[:5]]},
        }
    forgotten = archive_memories(candidates, user=user)
    titles = ", ".join(f"“{m.title}”" for m in forgotten)
    return {
        "ok": True,
        "user_message": f"Okay — I forgot {titles}.",
        "response_type": "memory_confirmation",
        "memoriesForgotten": [{"id": m.id, "title": m.title} for m in forgotten],
        "side_effects": [f"Archived memory #{m.id}: {m.title}" for m in forgotten],
        "undo": {"kind": "restore_memory", "id": forgotten[0].id} if forgotten else None,
    }
