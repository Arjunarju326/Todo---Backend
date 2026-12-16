"""Post-chat fact extraction — Niva learns lasting facts without being told "remember this".

Runs in a background thread after the reply is sent, so it never slows the chat.
Only the *user's own words* are used as the source (never web text or Niva's reply),
so untrusted content cannot write memories.
"""

from __future__ import annotations

import logging
import os
import re
import sys
import threading
from typing import Any

logger = logging.getLogger("niva.extractor")

MAX_MEMORIES = 500
MAX_FACTS_PER_TURN = 3

FIRST_PERSON = re.compile(r"\b(i|i'm|im|i've|ive|i'll|my|mine|we|our|me)\b", re.I)
QUESTION_START = re.compile(
    r"^\s*(what|why|how|when|where|who|which|can|could|should|is|are|do|does|did|tell me|explain)\b",
    re.I,
)
SKIP_INTENTS = {
    "memory.save",
    "memory.forget",
    "memory.recall",
    "profile.identity",
    "task.list",
    "task.complete",
    "doubt.save",
    "research.news",
    "research.web",
}

_STOP = set("the a an and or to of in on for is are was be it this that with my me i you your by at".split())


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9₹]+", (text or "").lower()) if len(w) > 2 and w not in _STOP}


def _is_testing() -> bool:
    return "test" in sys.argv[1:3] or os.environ.get("NIVA_DISABLE_BACKGROUND") == "1"


def enabled() -> bool:
    return os.environ.get("NIVA_AUTO_MEMORY", "1").strip().lower() not in ("0", "false", "no", "off")


def should_extract(message: str, intent: str = "") -> bool:
    text = (message or "").strip()
    if len(text) < 30 or intent in SKIP_INTENTS:
        return False
    if not FIRST_PERSON.search(text):
        return False
    if text.endswith("?") and QUESTION_START.search(text):
        return False
    return True


_HEURISTICS = [
    (re.compile(r"\b(?:i'?m|i am|we'?re|we are)\s+saving\s+(?:up\s+)?for\s+(.{3,90}?)(?:[.!?]|$)", re.I), "goal", 7, "Saving for {}"),
    (re.compile(r"\b(?:i|we)\s+(?:want|plan|hope)\s+to\s+((?:save|buy|learn|build|launch|start)\s+.{3,90}?)(?:[.!?]|$)", re.I), "goal", 6, "Wants to {}"),
    (re.compile(r"\b(?:i|we)\s+(?:earn|make)\s+((?:about |around |roughly )?₹?\s?[\d,\.]+\s?(?:k|lakh|lakhs|l)?\b.{0,30}?)(?:[.!?]|$)", re.I), "income", 7, "Earns {}"),
    (re.compile(r"\bmy (?:monthly )?(?:salary|income) is\s+((?:about |around )?₹?\s?[\d,\.]+\s?(?:k|lakh|lakhs|l)?)", re.I), "income", 7, "Monthly income is {}"),
    (re.compile(r"\b(?:i'?m|i am)\s+(?:currently\s+)?working\s+on\s+(.{3,90}?)(?:[.!?]|$)", re.I), "project", 6, "Working on {}"),
    (re.compile(r"\bi\s+work\s+(?:at|for|as)\s+(.{2,60}?)(?:[.!?,]|$)", re.I), "profile", 6, "Works {}"),
    (re.compile(r"\bi\s+live\s+in\s+(.{2,40}?)(?:[.!?,]|$)", re.I), "profile", 5, "Lives in {}"),
    (re.compile(r"\bi\s+(?:prefer|like|hate|love)\s+(.{3,70}?)(?:[.!?]|$)", re.I), "preference", 4, "Likes/prefers {}"),
]


def _heuristic_facts(message: str) -> list[dict[str, Any]]:
    """Cheap offline fallback so Niva still learns the obvious facts when the LLM is unavailable."""
    out: list[dict[str, Any]] = []
    text = (message or "").strip()
    for rx, tag, imp, template in _HEURISTICS:
        m = rx.search(text)
        if not m:
            continue
        rest = re.sub(r"\s+", " ", m.group(1)).strip(" ,.")
        content = template.format(rest)
        if 8 <= len(content) <= 260:
            out.append({"title": content[:60], "content": content, "tags": [tag], "importance": imp})
    return out[:MAX_FACTS_PER_TURN]


def extract_facts_and_graph(message: str) -> dict[str, Any]:
    """Extract facts, entities, and relations (LLM JSON with heuristic fallback)."""
    from api.niva.services import llm

    if not llm.available():
        return {"facts": _heuristic_facts(message), "entities": [], "relations": []}
    data = llm.generate_json(
        f"""From this message, list LASTING facts about the user (projects, goals, income, savings targets,
preferences, habits, job, location) plus any named entities (person, place, org, project, topic, asset)
and relationships. Skip small talk, questions, one-off errands and feelings of the moment.
Write each fact as one clean third-person sentence (e.g. "Saving ₹60,000 for a bike by March").

Message: {message!r}

Return ONLY JSON:
{{
  "facts":[{{"title":"short label","content":"one sentence","tags":["goal|project|income|preference|habit|profile"],"importance":1-10}}],
  "entities":[{{"kind":"person|place|org|project|topic|asset","name":"name","aliases":[],"attributes":{{}}}}],
  "relations":[{{"src":"entity or user","dst":"entity","relation":"snake_case_relation"}}]
}}
If nothing durable: {{"facts":[],"entities":[],"relations":[]}}""",
        temperature=0.1,
        timeout=25,
        model_name=llm.router_model(),
    )
    if data is None:
        return {"facts": _heuristic_facts(message), "entities": [], "relations": []}
    facts = data.get("facts") if isinstance(data, dict) else None
    out: list[dict[str, Any]] = []
    for f in (facts or [])[:MAX_FACTS_PER_TURN]:
        if not isinstance(f, dict):
            continue
        content = str(f.get("content") or "").strip()
        title = str(f.get("title") or "").strip()
        if len(content) < 8 or len(content) > 260:
            continue
        tags = [str(t).lower()[:30] for t in (f.get("tags") or []) if isinstance(t, str)][:4]
        try:
            imp = max(1, min(10, int(f.get("importance") or 5)))
        except (TypeError, ValueError):
            imp = 5
        out.append(
            {"title": title[:80] or content[:60], "content": content, "tags": tags, "importance": imp}
        )
    entities = [e for e in (data.get("entities") or []) if isinstance(e, dict)][:5]
    relations = [r for r in (data.get("relations") or []) if isinstance(r, dict)][:5]
    return {"facts": out, "entities": entities, "relations": relations}


def extract_facts(message: str) -> list[dict[str, Any]]:
    return extract_facts_and_graph(message)["facts"]


_CATEGORY_BY_TAG = {
    "goal": "goal",
    "project": "active_context",
    "income": "preference",
    "preference": "preference",
    "habit": "routine",
    "profile": "profile",
}


def _near_duplicate(user, content: str):
    from api.models import AssistantMemory

    new = _tokens(content)
    if not new:
        return None
    for m in AssistantMemory.objects.filter(user=user, is_active=True, status="active")[:150]:
        old = _tokens(f"{m.title} {m.content}")
        if old and len(new & old) / len(new | old) >= 0.6:
            return m
    return None


def _cap(user) -> None:
    from api.models import AssistantMemory

    ids = list(
        AssistantMemory.objects.filter(user=user, is_active=True, status="active")
        .order_by("-importance", "-updated_at")
        .values_list("id", flat=True)[MAX_MEMORIES:]
    )
    if ids:
        AssistantMemory.objects.filter(id__in=ids).update(is_active=False, status="archived")


def extract_and_save(user, message: str, intent: str = "") -> list[int]:
    """Synchronous core (also used by Celery workers, nightly jobs, and tests)."""
    from api.assistant_service import save_memories_from_specs
    from api.models import AssistantMemory
    from api.niva.flags import user_flag

    if not should_extract(message, intent):
        return []
    bundle = extract_facts_and_graph(message)
    facts = bundle["facts"]

    linked_entity_ids: list[int] = []
    has_person_entity = False
    if user_flag(user, "NIVA_ENTITY_GRAPH") and (bundle["entities"] or bundle["relations"]):
        try:
            from api.niva.services.memory.graph import add_relation, resolve_or_create_entity

            by_name: dict[str, Any] = {}
            for e in bundle["entities"]:
                kind = str(e.get("kind") or "topic").lower()
                name = str(e.get("name") or "").strip()
                if not name:
                    continue
                if kind == "person":
                    has_person_entity = True
                ent, _st = resolve_or_create_entity(
                    user,
                    kind=kind,
                    name=name,
                    aliases=e.get("aliases") if isinstance(e.get("aliases"), list) else [],
                    attributes=e.get("attributes") if isinstance(e.get("attributes"), dict) else {},
                )
                if ent:
                    by_name[name.lower()] = ent
                    linked_entity_ids.append(ent.id)
            for rel in bundle["relations"]:
                src_name = str(rel.get("src") or "").strip().lower()
                dst_name = str(rel.get("dst") or "").strip().lower()
                rel_name = str(rel.get("relation") or "").strip()
                if src_name == "user":
                    src_ent, _ = resolve_or_create_entity(user, kind="person", name="User", sensitivity="normal")
                else:
                    src_ent = by_name.get(src_name)
                dst_ent = by_name.get(dst_name)
                if src_ent and dst_ent and rel_name:
                    add_relation(user, src=src_ent, dst=dst_ent, relation=rel_name)
        except Exception as exc:
            logger.debug("entity graph extraction failed: %s", exc)

    saved: list[int] = []
    for fact in facts:
        dup = _near_duplicate(user, fact["content"])
        if dup:
            # Same fact again → refresh it rather than duplicate.
            dup.content = fact["content"][:4000]
            dup.importance = max(dup.importance or 5, fact["importance"])
            dup.save(update_fields=["content", "importance", "updated_at"])
            if linked_entity_ids:
                dup.entities.add(*linked_entity_ids)
            saved.append(dup.id)
            continue
        mems = save_memories_from_specs(
            [{"title": fact["title"], "content": fact["content"], "tags": fact["tags"] + ["auto"]}],
            user=user,
            source_message=message,
        )
        for m in mems:
            cat = next((_CATEGORY_BY_TAG[t] for t in fact["tags"] if t in _CATEGORY_BY_TAG), "general")
            sens = "private" if has_person_entity else "normal"
            AssistantMemory.objects.filter(id=m.id).update(
                category=cat,
                importance=fact["importance"],
                explicit=False,
                source_kind="user_implied",
                sensitivity=sens,
            )
            if linked_entity_ids:
                m.entities.add(*linked_entity_ids)
            saved.append(m.id)
    if saved:
        _cap(user)
    return saved


def schedule_extraction(user, message: str, intent: str = "", source_message_id: str = "") -> None:
    """Enqueue on Celery extraction queue when NIVA_QUEUE=1, else background thread."""
    if user is None or not enabled() or _is_testing() or not should_extract(message, intent):
        return
    user_id = getattr(user, "id", None)
    if not user_id:
        return

    from api.niva.flags import user_flag

    if user_flag(user, "NIVA_QUEUE"):
        try:
            from api.niva.tasks import extract_facts_task

            if extract_facts_task is not None:
                import hashlib

                msg_id = source_message_id or hashlib.sha256((message or "").encode("utf-8")).hexdigest()[:16]
                extract_facts_task.apply_async(
                    args=[user_id, message, intent, msg_id],
                    queue="extraction",
                )
                return
        except Exception as exc:
            logger.warning("Celery extract enqueue failed; using thread fallback: %s", exc)

    def _run() -> None:
        from django.contrib.auth import get_user_model
        from django.db import connection

        try:
            u = get_user_model().objects.filter(id=user_id).first()
            if u:
                extract_and_save(u, message, intent)
        except Exception as exc:  # noqa: BLE001
            logger.warning("auto memory failed: %s", str(exc)[:160])
        finally:
            connection.close()

    threading.Thread(target=_run, name="niva-extractor", daemon=True).start()
