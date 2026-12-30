"""Dayflow project index: screens, models, URLs, and a safe schema summary.

Search runs on the live index, so answers work before anyone presses Learn Project.
Learn Project stores the same items as knowledge chunks (no row data, no secrets).
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from typing import Any

from django.apps import apps
from django.conf import settings

PROJECT_ID_PREFIX = "proj:"
MAX_ITEMS = 400

# Questions about Dayflow itself, not general knowledge or the user's own rows.
PROJECT_PATTERNS: tuple[str, ...] = (
    r"\bwhere (do|can|should) i (add|create|find|see|open|set|log|track|change|edit)\b",
    r"\bwhich table\b",
    r"\bwhat table\b",
    r"\btable stores\b",
    r"\b(in|inside|about) dayflow\b",
    r"\bwhat can (you|niva) do\b",
    r"\bhow do i (add|create|log|open|find|set|save|track|change)\b.{0,48}\b(task|tasks|bill|bills|habit|habits|goal|goals|saving|savings|transaction|transactions|note|notes|event|events|project|projects|budget|budgets|emi|emis|debt|debts|calendar)\b",
    r"\bwhere (is|are) (the )?(savings|bills|tasks|habits|notes|settings|calendar|money)\b",
    r"\b(savings goals?|bills & emis|bills and emis)\b",
    r"\bhow (does|do) .{0,24}(dayflow|niva) work\b",
    r"\b(apis?|endpoints?)\b",
)

_SECRET_NAME = re.compile(r"(SECRET|KEY|TOKEN|PASSWORD|PASS|DSN)", re.I)
_BLOCKED_FIELDS = {
    "password",
    "token",
    "secret",
    "api_key",
    "session_key",
    "otp",
}
_STOP = {
    "the",
    "and",
    "for",
    "you",
    "your",
    "what",
    "where",
    "who",
    "how",
    "are",
    "is",
    "my",
    "me",
    "do",
    "can",
    "should",
    "add",
    "a",
    "an",
    "to",
    "in",
    "on",
    "of",
    "i",
    "does",
    "this",
    "that",
    "table",
    "tables",
    "stores",
    "stored",
    "screen",
    "rows",
    "model",
    "from",
    "about",
}


_INTERNALS = re.compile(
    r"\b(apis?|endpoints?|routes?|tables?|schema|database|db|columns?|models?\.py|django|"
    r"source ?code|codebase|backend|frontend|server|prompts?|system prompt|tech ?stack|"
    r"llm|gemini|which (ai )?model|tools? (do|does) (you|niva) (use|call)|"
    r"(how|what) (are|is|were|was) (you|niva|dayflow) (built|made|coded|developed|programmed)|"
    r"(built|made|coded|developed) (with|on|using)|internals?|architecture)\b",
    re.I,
)


def looks_like_project_question(message: str) -> bool:
    text = (message or "").lower()
    return any(re.search(pat, text) for pat in PROJECT_PATTERNS)


def is_internals_question(message: str) -> bool:
    """Asks how Dayflow/Niva is built: tables, APIs, code, models, prompts."""
    return bool(_INTERNALS.search(message or ""))


def public_lead(lead: str) -> str:
    """Screen help without table, model, or field names."""
    kept = [s for s in re.split(r"(?<=\.)\s+", lead or "") if not re.search(r"\b(table|model|field|api_)\w*", s, re.I)]
    return " ".join(kept).strip() or lead


def schema_summary() -> str:
    """Tables and columns for the Dayflow app. No row data."""
    lines: list[str] = []
    for model in apps.get_models():
        if model._meta.app_label != "api":
            continue
        table = model._meta.db_table
        lines.append(f"TABLE {table} — model {model.__name__}")
        for field in model._meta.get_fields():
            if not getattr(field, "concrete", False):
                continue
            name = getattr(field, "column", None) or field.name
            if str(name).lower() in _BLOCKED_FIELDS:
                continue
            rel = ""
            if getattr(field, "is_relation", False) and getattr(field, "related_model", None):
                rel = f" -> {field.related_model._meta.db_table}"
            lines.append(f"  {name}: {field.get_internal_type()}{rel}")
    return "\n".join(lines)


def collect_items() -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    items.extend(_screen_items())
    items.extend(_model_items())
    items.append(_settings_item())
    schema = schema_summary()
    if schema:
        items.append(
            {
                "source_id": "proj:schema",
                "kind": "model",
                "title": "Database schema",
                "lead": "Dayflow table names come from the Django models in api.",
                "text": "Database schema (no row data).\n" + schema[:6000],
            }
        )
    return items[:MAX_ITEMS]


def search_project(query: str, *, top_k: int = 5) -> list[dict[str, Any]]:
    q = (query or "").strip()
    if not q:
        return []
    if re.search(r"\bwhat can (you|niva) do\b|\b(in|inside|about) dayflow\b", q.lower()):
        screens = [item for item in collect_items() if item.get("kind") == "screen"]
        return screens[: max(1, min(top_k, 8))]
    ranked = []
    for item in collect_items():
        score = _score(q, item)
        if score <= 0:
            continue
        ranked.append((score, item))
    ranked.sort(key=lambda pair: pair[0], reverse=True)
    return [item for _, item in ranked[: max(1, min(top_k, 8))]]


def format_project_answer(query: str, hits: list[dict[str, Any]]) -> str:
    if not hits:
        return (
            "I looked through Dayflow’s screens and tables and didn’t find that. "
            "Press Learn Project in Settings and ask me again."
        )
    lines = [hits[0]["lead"]]
    seen = {hits[0]["lead"]}
    for hit in hits[1:4]:
        lead = hit.get("lead") or ""
        if not lead or lead in seen:
            continue
        seen.add(lead)
        lines.append(f"• {lead}")
    lines.append("That’s from the Dayflow project index, not a guess.")
    return "\n".join(lines)


def learn_project(*, force_embed: bool = False) -> dict[str, Any]:
    """Store the index as shared knowledge chunks. Search does not require this."""
    from api.assistant_service import _upsert_chunk, embed_texts
    from api.models import AssistantChunk, AssistantSourceType

    items = collect_items()
    live_ids: list[str] = []
    embedded = 0
    for item in items:
        sid = str(item["source_id"])[:64]
        live_ids.append(sid)
        content = item["text"]
        digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:16]
        existing = AssistantChunk.objects.filter(
            user=None,
            source_type=AssistantSourceType.KNOWLEDGE,
            source_id=sid,
        ).first()
        changed = not existing or existing.content != content
        emb: list[float] = []
        if existing and isinstance(existing.embedding, list):
            emb = existing.embedding
        if force_embed and (changed or not emb):
            try:
                emb = embed_texts([f"{item['title']}\n{content[:2000]}"])[0]
                embedded += 1
            except Exception:
                emb = emb or []
        _upsert_chunk(
            source_type=AssistantSourceType.KNOWLEDGE,
            source_id=sid,
            title=str(item["title"])[:255],
            content=content,
            embedding=emb,
            metadata={
                "kind": item["kind"],
                "project_index": True,
                "content_hash": digest,
                "lead": item.get("lead") or "",
            },
            user=None,
        )
    removed, _ = (
        AssistantChunk.objects.filter(
            user=None,
            source_type=AssistantSourceType.KNOWLEDGE,
            source_id__startswith=PROJECT_ID_PREFIX,
        )
        .exclude(source_id__in=live_ids)
        .delete()
    )
    # API routes are never part of what Niva is allowed to say.
    api_removed, _ = AssistantChunk.objects.filter(
        source_type=AssistantSourceType.KNOWLEDGE,
        source_id__startswith="proj:api:",
    ).delete()
    removed += api_removed
    by_kind = dict(Counter(item["kind"] for item in items))
    return {
        "items": len(items),
        "byKind": by_kind,
        "embedded": embedded,
        "removed": removed,
    }


def _score(query: str, item: dict[str, Any]) -> float:
    q = query.lower()
    blob = f"{item.get('title', '')} {item.get('text', '')} {item.get('lead', '')}".lower()
    score = 0.0
    if q and q in blob:
        score += 3.0
    tokens = [t for t in re.split(r"\W+", q) if len(t) > 2 and t not in _STOP]
    overlap = 0.0
    for token in tokens:
        if token in blob or (token.endswith("s") and token[:-1] in blob):
            overlap += 1.0
    if overlap <= 0 and q not in blob:
        return 0.0
    kind = item.get("kind")
    if kind in ("model", "settings") and not re.search(
        r"\b(table|tables|column|columns|schema|model|models|stores|stored|database|db|timezone|settings?)\b", q
    ):
        return 0.0
    score += overlap
    if overlap > 0 and kind == "model" and re.search(r"\b(table|tables|column|schema|model|stores|stored)\b", q):
        score += 2.5
    if overlap > 0 and kind == "screen" and re.search(r"\b(where|screen|page|add|open|find|tab)\b", q):
        score += 2.5
    if kind == "settings" and re.search(r"\b(setting|settings|timezone)\b", q):
        score += 2.0
    return score


def _screen_items() -> list[dict[str, Any]]:
    navbar = settings.BASE_DIR.parent / "frontend" / "src" / "components" / "Navbar.tsx"
    text = navbar.read_text(encoding="utf-8") if navbar.exists() else ""
    found: list[tuple[str, str]] = []
    for match in re.finditer(
        r'\{\s*label:\s*"([^"]+)"\s*,\s*tab:\s*"([^"]+)"\s*,\s*section:\s*"([^"]+)"',
        text,
    ):
        label, tab, section = match.group(1), match.group(2), match.group(3)
        parent = _tab_label(tab)
        path = f"{parent} → {label}" if parent and parent != label else label
        found.append((path, section))
    for match in re.finditer(r'\{\s*id:\s*"([^"]+)"\s*,\s*label:\s*"([^"]+)"', text):
        tab_id, label = match.group(1), match.group(2)
        if any(label == path or path.endswith(label) for path, _ in found):
            continue
        found.append((label, tab_id))

    if not found:
        found = [
            ("Dashboard", "dashboard"),
            ("Tasks", "tasks"),
            ("Calendar", "schedule"),
            ("Money → Transactions", "transactions"),
            ("Money → Budgets", "budgets"),
            ("Money → Bills & EMIs", "bills"),
            ("Money → Debts", "debts"),
            ("Money → Savings Goals", "savings"),
            ("Habits", "habits"),
            ("Notes & Inbox", "inbox"),
            ("Growth → Learning", "learning"),
            ("Growth → Career", "career"),
            ("Projects", "projects"),
            ("Niva", "smrti"),
            ("Settings", "settings"),
            ("Reports", "reports"),
        ]

    items = []
    for path, section in found:
        note = _screen_note(path, section)
        slug = re.sub(r"[^a-z0-9]+", "-", path.lower()).strip("-")[:40]
        items.append(
            {
                "source_id": f"proj:screen:{slug}"[:64],
                "kind": "screen",
                "title": path,
                "lead": note,
                "text": f"Screen {path}. {note}",
            }
        )
    return items


def _tab_label(tab: str) -> str:
    return {
        "finance": "Money",
        "growth": "Growth",
        "tasks": "Tasks",
        "dashboard": "Dashboard",
        "schedule": "Calendar",
        "habits": "Habits",
        "inbox": "Notes",
        "smrti": "Niva",
        "settings": "Settings",
        "reports": "Reports",
    }.get(tab, "")


def _screen_note(path: str, section: str) -> str:
    key = section.lower()
    notes = {
        "savings": "Open Money in the sidebar, then Savings Goals. That is where a savings target is set. The number is stored on UserSettings (table api_usersettings, field savings_target).",
        "bills": "Open Money, then Bills & EMIs. Bills are stored in table api_bill (model Bill).",
        "transactions": "Open Money, then Transactions. Rows are stored in table api_transaction (model Transaction).",
        "budgets": "Open Money, then Budgets. Monthly income, EMI, and the savings target are on Settings and table api_usersettings.",
        "debts": "Open Money, then Debts. Rows are stored in table api_debt (model Debt).",
        "learning": "Open Growth, then Learning. Goals are stored in table api_learninggoal (model LearningGoal).",
        "career": "Open Growth, then Career. Applications are stored in table api_jobapplication (model JobApplication).",
        "projects": "Projects open from the Tasks area (tag or the Projects window on the PC desktop). Rows are stored in table api_project (model Project).",
        "tasks": "Tasks are their own screen. Rows are stored in table api_task (model Task).",
        "schedule": "Calendar shows events. Rows are stored in table api_calendarevent (model CalendarEvent).",
        "habits": "Habits are their own screen. Rows are stored in table api_habit (model Habit).",
        "inbox": "Notes and Inbox hold notes. Rows are stored in table api_note (model Note).",
        "notes": "Notes and Inbox hold notes. Rows are stored in table api_note (model Note).",
        "smrti": "Niva is the assistant chat. Ask her here, or open the Niva window on the PC desktop.",
        "niva": "Niva is the assistant chat. Ask her here, or open the Niva window on the PC desktop.",
        "settings": "Settings holds your name, currency, income, EMI, savings target, and timezone.",
        "dashboard": "Dashboard is the home screen: today’s tasks, money, habits, and bills.",
        "reports": "Reports summarizes tasks, money, and learning. It reads the same tables as those screens.",
    }
    if key in notes:
        # Product help should explain the screen, not expose database names.
        return re.sub(r"\s*(?:The number is stored|Bills are stored|Rows are stored|Goals are stored|Applications are stored|It reads the same tables).*", "", notes[key]).replace(" and table api_usersettings", "")
    if "savings" in path.lower():
        return _screen_note(path, "savings")
    if "bill" in path.lower():
        return _screen_note(path, "bills")
    return f"Open {path} from the Dayflow sidebar."


def _model_items() -> list[dict[str, Any]]:
    items = []
    for model in apps.get_models():
        if model._meta.app_label != "api":
            continue
        table = model._meta.db_table
        fields = []
        for field in model._meta.get_fields():
            if not getattr(field, "concrete", False):
                continue
            name = getattr(field, "column", None) or field.name
            if str(name).lower() in _BLOCKED_FIELDS:
                continue
            fields.append(f"{name}:{field.get_internal_type()}")
        lead = f"{model.__name__} rows are stored in table {table}."
        items.append(
            {
                "source_id": f"proj:model:{table}"[:64],
                "kind": "model",
                "title": f"{model.__name__} ({table})",
                "lead": lead,
                "text": (
                    f"Model {model.__name__} (table {table}), app {model._meta.app_label}. "
                    f"{lead} Fields: " + ", ".join(fields)
                ),
            }
        )
    return items


def _settings_item() -> dict[str, Any]:
    zone = str(getattr(settings, "TIME_ZONE", "Asia/Kolkata"))
    language = str(getattr(settings, "LANGUAGE_CODE", "en"))
    text = (
        f"Dayflow settings that are safe to mention: TIME_ZONE={zone}, LANGUAGE_CODE={language}. "
        "Secrets, keys, and passwords are not indexed."
    )
    return {
        "source_id": "proj:settings",
        "kind": "settings",
        "title": "Settings",
        "lead": f"The app timezone is {zone}.",
        "text": text,
    }
