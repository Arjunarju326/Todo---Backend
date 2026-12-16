"""Entity graph for Niva 3.0 — people, places, organizations, projects, topics, assets."""

from __future__ import annotations

import difflib
import re
from typing import Any

from django.db.models import Q

from api.models import AssistantMemory, NivaEntity, NivaRelation

VALID_KINDS = {"person", "place", "org", "project", "topic", "asset"}


def _norm(name: str) -> str:
    return re.sub(r"\s+", " ", (name or "").strip()).lower()


def find_entity_candidates(
    user,
    name: str,
    *,
    kind: str | None = None,
    threshold: float = 0.9,
) -> list[NivaEntity]:
    """Match exact name, aliases, or fuzzy ratio >= threshold."""
    if not user or not (name or "").strip():
        return []
    target = _norm(name)
    qs = NivaEntity.objects.filter(user=user, is_active=True)
    if kind and kind in VALID_KINDS:
        qs = qs.filter(kind=kind)

    exact: list[NivaEntity] = []
    fuzzy: list[tuple[float, NivaEntity]] = []
    for ent in qs[:200]:
        names = [_norm(ent.name)] + [_norm(a) for a in (ent.aliases or []) if isinstance(a, str)]
        if target in names:
            exact.append(ent)
            continue
        best = max((difflib.SequenceMatcher(None, target, n).ratio() for n in names if n), default=0.0)
        if best >= threshold:
            fuzzy.append((best, ent))
    if exact:
        return exact
    fuzzy.sort(key=lambda pair: pair[0], reverse=True)
    return [ent for _, ent in fuzzy]


def resolve_or_create_entity(
    user,
    *,
    kind: str,
    name: str,
    aliases: list[str] | None = None,
    attributes: dict[str, Any] | None = None,
    importance: int = 5,
    sensitivity: str | None = None,
) -> tuple[NivaEntity | None, str]:
    """Return ``(entity, status)`` where status is ``created|matched|ambiguous``."""
    clean_name = re.sub(r"\s+", " ", (name or "").strip())[:120]
    if not user or not clean_name:
        return None, "ignored"
    clean_kind = kind if kind in VALID_KINDS else "topic"
    candidates = find_entity_candidates(user, clean_name, kind=clean_kind)
    if len(candidates) > 1:
        # Ask the user when two distinct entities tie rather than guessing.
        try:
            from api.models import NivaPendingAction

            NivaPendingAction.objects.create(
                user=user,
                kind="entity_disambiguation",
                payload={
                    "name": clean_name,
                    "kind": clean_kind,
                    "candidates": [{"id": c.id, "name": c.name} for c in candidates[:4]],
                },
            )
        except Exception:
            pass
        return candidates[0], "ambiguous"

    if len(candidates) == 1:
        ent = candidates[0]
        changed = False
        existing_aliases = list(ent.aliases or [])
        for a in aliases or []:
            if isinstance(a, str) and a.strip() and a.strip() not in existing_aliases and _norm(a) != _norm(ent.name):
                existing_aliases.append(a.strip()[:80])
                changed = True
        if clean_name.lower() != ent.name.lower() and clean_name not in existing_aliases:
            existing_aliases.append(clean_name[:80])
            changed = True
        if attributes and isinstance(attributes, dict):
            merged_attrs = dict(ent.attributes or {})
            merged_attrs.update(attributes)
            if merged_attrs != (ent.attributes or {}):
                ent.attributes = merged_attrs
                changed = True
        if changed:
            ent.aliases = existing_aliases[:16]
            ent.save(update_fields=["aliases", "attributes", "updated_at"])
        return ent, "matched"

    sens = sensitivity or ("private" if clean_kind == "person" else "normal")
    clean_aliases = [
        str(a).strip()[:80]
        for a in (aliases or [])
        if isinstance(a, str) and a.strip() and _norm(a) != _norm(clean_name)
    ][:16]
    ent = NivaEntity.objects.create(
        user=user,
        kind=clean_kind,
        name=clean_name,
        aliases=clean_aliases,
        attributes=dict(attributes or {}),
        importance=max(1, min(10, int(importance or 5))),
        sensitivity=sens,
        is_active=True,
    )
    return ent, "created"


def add_relation(
    user,
    *,
    src: NivaEntity,
    dst: NivaEntity,
    relation: str,
    confidence: float = 0.75,
    since=None,
) -> NivaRelation | None:
    if not user or not src or not dst or not (relation or "").strip():
        return None
    rel_name = re.sub(r"\s+", "_", relation.strip().lower())[:40]
    existing = NivaRelation.objects.filter(
        user=user, src=src, dst=dst, relation=rel_name, is_active=True
    ).first()
    if existing:
        if confidence > existing.confidence:
            existing.confidence = confidence
            existing.save(update_fields=["confidence"])
        return existing
    return NivaRelation.objects.create(
        user=user,
        src=src,
        dst=dst,
        relation=rel_name,
        confidence=max(0.0, min(1.0, float(confidence))),
        since=since,
        is_active=True,
    )


def neighbors(entity: NivaEntity, *, depth: int = 1) -> list[dict[str, Any]]:
    """Return 1-hop (or bounded multi-hop) neighbors for ``entity``."""
    if not entity:
        return []
    visited = {entity.id}
    frontier = [entity]
    out: list[dict[str, Any]] = []
    for _ in range(max(1, min(depth, 2))):
        next_frontier: list[NivaEntity] = []
        for cur in frontier:
            rels = NivaRelation.objects.filter(
                Q(src=cur) | Q(dst=cur), user=entity.user, is_active=True
            ).select_related("src", "dst")[:20]
            for r in rels:
                other = r.dst if r.src_id == cur.id else r.src
                direction = "out" if r.src_id == cur.id else "in"
                out.append(
                    {
                        "relation": r.relation,
                        "direction": direction,
                        "entity_id": other.id,
                        "kind": other.kind,
                        "name": other.name,
                        "attributes": other.attributes,
                    }
                )
                if other.id not in visited:
                    visited.add(other.id)
                    next_frontier.append(other)
        frontier = next_frontier
    return out


def context_for(user, message: str, *, limit: int = 5) -> dict[str, Any]:
    """Find entities mentioned in ``message`` and return their attributes/neighbors/memory IDs."""
    if not user or not (message or "").strip():
        return {"entities": [], "memory_ids": [], "text": ""}
    lower = message.lower()
    matched: list[NivaEntity] = []
    for ent in NivaEntity.objects.filter(user=user, is_active=True)[:200]:
        terms = [ent.name] + [a for a in (ent.aliases or []) if isinstance(a, str)]
        if any(t and re.search(rf"\b{re.escape(t.lower())}\b", lower) for t in terms):
            matched.append(ent)
        if len(matched) >= limit:
            break
    if not matched:
        return {"entities": [], "memory_ids": [], "text": ""}

    mem_ids = list(
        AssistantMemory.objects.filter(
            user=user, is_active=True, status="active", entities__in=matched
        )
        .values_list("id", flat=True)
        .distinct()[:12]
    )
    lines: list[str] = []
    serialized: list[dict[str, Any]] = []
    for ent in matched:
        nbrs = neighbors(ent, depth=1)[:4]
        attr_str = ", ".join(f"{k}={v}" for k, v in (ent.attributes or {}).items())
        line = f"- [{ent.kind}] {ent.name}" + (f" ({attr_str})" if attr_str else "")
        if nbrs:
            line += " | " + "; ".join(f"{n['relation']} {n['name']}" for n in nbrs)
        lines.append(line)
        serialized.append(
            {
                "id": ent.id,
                "kind": ent.kind,
                "name": ent.name,
                "attributes": ent.attributes,
                "neighbors": nbrs,
            }
        )
    return {
        "entities": serialized,
        "memory_ids": mem_ids,
        "text": "Known entities:\n" + "\n".join(lines),
    }


def forget_person(user, name: str) -> dict[str, Any]:
    """Archive a person entity, its relations, and linked memories."""
    cands = find_entity_candidates(user, name, kind="person", threshold=0.88)
    if not cands:
        return {"archived_entities": 0, "archived_memories": 0}
    ent_ids = [e.id for e in cands]
    archived_entities = NivaEntity.objects.filter(user=user, id__in=ent_ids).update(is_active=False)
    NivaRelation.objects.filter(user=user).filter(Q(src_id__in=ent_ids) | Q(dst_id__in=ent_ids)).update(
        is_active=False
    )
    mems = AssistantMemory.objects.filter(user=user, entities__in=cands, is_active=True)
    archived_memories = mems.update(is_active=False, status="archived")
    return {"archived_entities": archived_entities, "archived_memories": archived_memories}


# ── Tool handlers ──────────────────────────────────────────────────────────


def entity_lookup(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del draft_task
    entities = (intent or {}).get("entities") or {}
    query = str(entities.get("name") or entities.get("query") or message or "").strip()
    cands = find_entity_candidates(user, query, threshold=0.72)
    if not cands:
        ctx = context_for(user, message)
        if not ctx["entities"]:
            return {
                "ok": True,
                "tool": "entity_lookup",
                "response_type": "text",
                "user_message": "I don't have a saved profile or entity matching that yet.",
                "data": {"entities": []},
            }
        rows = ctx["entities"]
    else:
        rows = [
            {
                "id": e.id,
                "kind": e.kind,
                "name": e.name,
                "aliases": e.aliases,
                "attributes": e.attributes,
                "neighbors": neighbors(e, depth=1)[:5],
            }
            for e in cands[:5]
        ]
    summary = "\n".join(
        f"• {r['name']} ({r['kind']})"
        + (f": {', '.join(f'{k}={v}' for k, v in (r.get('attributes') or {}).items())}" if r.get("attributes") else "")
        for r in rows
    )
    return {
        "ok": True,
        "tool": "entity_lookup",
        "response_type": "text",
        "user_message": summary,
        "data": {"entities": rows},
    }


def entity_update(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del draft_task
    entities = (intent or {}).get("entities") or {}
    name = str(entities.get("name") or "").strip()
    kind = str(entities.get("kind") or "topic").strip()
    attrs = entities.get("attributes") if isinstance(entities.get("attributes"), dict) else {}
    if not name:
        return {
            "ok": False,
            "tool": "entity_update",
            "response_type": "clarification",
            "user_message": "Tell me which person, project, or entity to update.",
        }
    ent, status = resolve_or_create_entity(user, kind=kind, name=name, attributes=attrs)
    if not ent:
        return {"ok": False, "tool": "entity_update", "user_message": "Could not update entity."}
    return {
        "ok": True,
        "tool": "entity_update",
        "response_type": "memory_confirmation",
        "user_message": f"Updated {ent.name} ({status}).",
        "data": {"entity_id": ent.id, "status": status},
    }


def entity_merge(*, user, message: str = "", intent: dict | None = None, draft_task=None) -> dict[str, Any]:
    del message, draft_task
    entities = (intent or {}).get("entities") or {}
    src_id = entities.get("source_id")
    dst_id = entities.get("target_id")
    src = NivaEntity.objects.filter(user=user, id=src_id, is_active=True).first()
    dst = NivaEntity.objects.filter(user=user, id=dst_id, is_active=True).first()
    if not src or not dst or src.id == dst.id:
        return {
            "ok": False,
            "tool": "entity_merge",
            "response_type": "clarification",
            "user_message": "Specify two distinct entities to merge.",
        }
    aliases = list(dst.aliases or [])
    for a in [src.name] + list(src.aliases or []):
        if a and a not in aliases and _norm(a) != _norm(dst.name):
            aliases.append(a)
    merged_attrs = dict(src.attributes or {})
    merged_attrs.update(dst.attributes or {})
    dst.aliases = aliases[:16]
    dst.attributes = merged_attrs
    dst.save(update_fields=["aliases", "attributes", "updated_at"])
    NivaRelation.objects.filter(user=user, src=src).update(src=dst)
    NivaRelation.objects.filter(user=user, dst=src).update(dst=dst)
    for mem in AssistantMemory.objects.filter(user=user, entities=src):
        mem.entities.add(dst)
        mem.entities.remove(src)
    src.is_active = False
    src.save(update_fields=["is_active", "updated_at"])
    return {
        "ok": True,
        "tool": "entity_merge",
        "response_type": "memory_confirmation",
        "user_message": f"Merged {src.name} into {dst.name}.",
        "data": {"target_id": dst.id},
    }
