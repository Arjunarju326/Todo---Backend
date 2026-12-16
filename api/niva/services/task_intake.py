"""Task intake — ask for project + timeline before saving, instead of dumping text into tasks.

Flow
----
1. ``plan_tasks`` turns a message into clean task items (Gemini JSON, regex fallback).
2. If an item has no deadline (or is project-ish with no project) Niva asks ONE short
   follow-up and stores the draft in ``NivaPendingAction``.
3. ``handle_pending`` reads the user's next message ("Dayflow, by Friday" /
   "no deadline" / "cancel") and then saves the tasks.

Tasks are only written once the user has answered or explicitly skipped.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from typing import Any

from django.utils import timezone

from api.models import NivaPendingAction

KIND = "task_intake"
PENDING_TTL_MINUTES = 30
MAX_ROUNDS = 2

SKIP_RE = re.compile(
    r"\b(no (deadline|due|time ?line|date|rush)|without (a )?(deadline|date)|"
    r"skip( it)?|just add( it| them)?|add (it |them )?anyway|any ?time|whenever|"
    r"not sure|no idea|don'?t know|later|someday)\b",
    re.I,
)
CANCEL_RE = re.compile(
    r"^\s*(cancel|never ?mind|forget (it|that)|stop|don'?t add|no thanks?|leave it)\b",
    re.I,
)
# A reply that starts like a fresh request/question is not an answer to "which project / when?".
NEW_TOPIC_RE = re.compile(
    r"^\s*(?:tell|what|who|how|why|when|where|which|explain|show|give|list|can|could|would|"
    r"is|are|do|does|did|hi|hello|hey|thanks|thank|add|create|remind|mark|delete|open|find|"
    r"search|help|any|news|whats|what's)\b",
    re.I,
)
PROJECTISH_RE = re.compile(
    r"\b(project|client|deploy|deployment|domain|hosting|website|app|release|"
    r"launch|sprint|erp|jenkins|api|backend|frontend|feature|bug|code|repo)\b",
    re.I,
)
# Phrases that carry a date/time so we can strip them when guessing a project name.
DATE_PHRASE_RE = re.compile(
    r"\b(?:(?:by|before|on|at|in|within|till|until|next|this|coming|end of|eod)\s+)+"
    r"(?:the\s+)?(?:week|month|year)\b|"
    r"\b(?:(?:by|before|on|at|in|within|till|until|next|this|coming|end of|eod)\s+)*"
    r"(?:today|tonight|tomorrow|tomarow|tommorow|day after tomorrow|"
    r"monday|tuesday|wednesday|thursday|friday|saturday|sunday|weekend|"
    r"\d+\s*(?:days?|weeks?|months?|hours?|hrs?)|"
    r"\d{1,2}[:.]\d{2}\s*(?:am|pm)?|\d{1,2}\s*(?:am|pm)|"
    r"\d{1,2}(?:st|nd|rd|th)?(?:\s+of)?\s+(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*|"
    r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\s+\d{1,2}(?:st|nd|rd|th)?)\b",
    re.I,
)
LEAD_FILLER_RE = re.compile(
    r"^(?:\s*(?:ok(?:ay)?|hey|hi|niva|please|also|and then|and|then|so|well|"
    r"i\s+(?:need|have|want|got|should|must|gotta)\s+to|i'?m going to|i will|i'?ll|"
    r"need(?:d{1,2})?\s+to|needd\s+to|have to|has to|want to|should|must|"
    r"remind me to|remember to|add(?: a)? task(?: to)?|create(?: a)? task(?: to)?|"
    r"new task(?: to)?|to)\b[\s,:-]*)+",
    re.I,
)
WEEKDAYS = {
    "mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6,
}


# ── helpers ────────────────────────────────────────────────────────────────


def _now() -> datetime:
    return timezone.localtime()


def _end_of_day(d) -> datetime:
    return timezone.make_aware(datetime.combine(d, datetime.min.time())).replace(hour=18)


def parse_due(text: str) -> datetime | None:
    """Best-effort due date: legacy parser + weekdays, 'next week', 'in N days'."""
    from api.assistant_service import _parse_chunk_due

    now = _now()
    lower = (text or "").lower()

    m = re.search(r"\bin\s+(\d+)\s*(day|days|week|weeks|month|months)\b", lower)
    if m:
        n = int(m.group(1))
        unit = m.group(2)
        days = n * (30 if unit.startswith("month") else 7 if unit.startswith("week") else 1)
        return _end_of_day(now.date() + timedelta(days=days))
    if re.search(r"\bnext week\b", lower):
        return _end_of_day(now.date() + timedelta(days=7))
    if re.search(r"\b(?:this|end of(?: the)?)\s+week\b|\bweekend\b|\beow\b", lower):
        days = (4 - now.weekday()) % 7  # this Friday
        return _end_of_day(now.date() + timedelta(days=days))
    if re.search(r"\bnext month\b|\bend of (?:the )?month\b", lower):
        return _end_of_day(now.date() + timedelta(days=30))
    wd = re.search(
        r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", lower
    ) or re.search(
        r"\b(?:by|on|before|this|next|till|until)\s+(mon|tues?|wed|thu(?:rs?)?|fri|sat|sun)\b",
        lower,
    )
    if wd:
        target = WEEKDAYS[wd.group(1)[:3]]
        ahead = (target - now.weekday()) % 7 or 7
        d = now.date() + timedelta(days=ahead)
        if re.search(r"(\d{1,2})[:.](\d{2})\s*(am|pm)?", lower):
            base = _parse_chunk_due(f"{text} tomorrow", now)
            if base:
                return base.replace(year=d.year, month=d.month, day=d.day)
        return _end_of_day(d)
    return _parse_chunk_due(text or "", now)


def _clean_title(text: str) -> str:
    title = (text or "").strip()
    title = LEAD_FILLER_RE.sub("", title)
    # "add milk to my list" → "Milk": the list is where it goes, not part of the title.
    title = re.sub(r"^(?:add|put)\s+(?=\S)", "", title, flags=re.I)
    title = re.sub(
        r"\s+(?:to|on|in|into)\s+(?:my|the|our)\s+(?:to-?do\s+|task\s+|shopping\s+|grocery\s+)?(?:list|tasks?)\b\s*$",
        "",
        title,
        flags=re.I,
    )
    title = DATE_PHRASE_RE.sub(" ", title)
    title = re.sub(r"\b(also|please|ok|okay)\b\s*$", "", title, flags=re.I)
    title = re.sub(r"\s+", " ", title).strip(" .,!;:-")
    if not title:
        return ""
    return title[0].upper() + title[1:]


def _detect_project(text: str) -> str | None:
    m = re.search(
        r"\b(?:for|in|on|under)\s+(?:the\s+|my\s+)?([A-Za-z][\w\-]*(?:\s+[A-Za-z][\w\-]*){0,2})\s+project\b",
        text,
    )
    if m:
        name = m.group(1).strip()
        if name.lower() not in {"this", "that", "new", "my", "the", "a", "our", "same", "current"}:
            return name[:60]
    m = re.search(r"\bproject\s*[:\-]\s*([A-Za-z][\w\- ]{1,40})", text, re.I)
    if m:
        return m.group(1).strip()[:60]
    return None


def known_projects(user) -> list[str]:
    """Project names the user already uses (task tags + saved memories)."""
    from api.models import AssistantMemory, Project, Task

    names: list[str] = []
    try:
        for tags in (
            Task.objects.filter(user=user).order_by("-created_at").values_list("tags", flat=True)[:120]
        ):
            for t in tags or []:
                if isinstance(t, str) and t.startswith("project:"):
                    n = t.split(":", 1)[1].strip()
                    if n and n not in names:
                        names.append(n)
        for project_name in Project.objects.filter(user=user).order_by("name").values_list("name", flat=True)[:20]:
            n = (project_name or "").strip()
            if n and n not in names:
                names.append(n)
        for mem in AssistantMemory.objects.filter(
            user=user, is_active=True, tags__contains=["project"]
        )[:10]:
            n = (mem.title or "").strip()
            if n and n not in names:
                names.append(n[:40])
    except Exception:
        pass
    return names[:5]


# ── planning ───────────────────────────────────────────────────────────────


def _heuristic_items(message: str) -> list[dict[str, Any]]:
    parts = re.split(
        r"\s*(?:;|\n+|\band then\b|\balso\b|\bpinne\b|\band\b(?=\s+(?:i\s+)?(?:need|needd|have|want|should|must|to|start|add|call|buy|pay|send|finish|fix|set|create|check|book|renew)))",
        message,
        flags=re.I,
    )
    items: list[dict[str, Any]] = []
    for part in parts:
        part = (part or "").strip(" .,!")
        title = _clean_title(part)
        if len(title) < 3:
            continue
        due = parse_due(part)
        items.append(
            {
                "title": title[:255],
                "project": _detect_project(part),
                "due": due.isoformat() if due else None,
                "priority": "HIGH" if re.search(r"\b(urgent|asap|important)\b", part, re.I) else "MEDIUM",
                "category": None,
            }
        )
    return items[:8]


LIST_RE = re.compile(
    r"^\s*(?:please\s+)?(?:add|create|make|set up)\s+(?:(?:\d+|a|two|three|four|five|six|these|some|my)\s+)?"
    r"(?:new\s+)?tasks?\s*[:\-]\s*(?P<body>.+)$",
    re.I | re.S,
)
SHARED_TAIL_RE = re.compile(
    r"(?:\s*[-–—,;]\s*|\s+)(?:all\s+|everything\s+)?"
    r"(?P<tail>(?:by|before|due|on|within|in)\s+(?!the\b)[^,;]+)$",
    re.I,
)


def _explicit_list_items(message: str) -> list[dict[str, Any]]:
    """'add three tasks: a, b, c - all by next week' → three tasks sharing one deadline."""
    m = LIST_RE.match(message or "")
    if not m:
        return []
    body = m.group("body").strip().rstrip(".!")
    shared_due = None
    tail = SHARED_TAIL_RE.search(body)
    if tail:
        shared_due = parse_due(tail.group("tail"))
        if shared_due:
            body = body[: tail.start()].strip()
    parts = [p.strip() for p in re.split(r",|\band\b|;|\n", body, flags=re.I) if p.strip()]
    if len(parts) < 2:
        return []
    items = []
    for part in parts[:8]:
        title = _clean_title(part)
        if len(title) < 3:
            continue
        due = shared_due or parse_due(part)
        items.append(
            {
                "title": title[:255],
                "project": _detect_project(part),
                "due": due.isoformat() if due else None,
                "priority": "MEDIUM",
                "category": None,
            }
        )
    return items if len(items) >= 2 else []


def plan_tasks(message: str, *, user, history: list | None = None) -> list[dict[str, Any]]:
    """Turn a chat message into clean task items."""
    from api.assistant_service import _resolve_create_source
    from api.niva.services import llm

    source = _resolve_create_source(message, history or []) or message
    now = _now()
    items: list[dict[str, Any]] = _explicit_list_items(source)
    if items:
        return items

    if llm.available():
        projects = known_projects(user)
        data = llm.generate_json(
            f"""You turn a chat message into Dayflow tasks.
Now: {now.isoformat()} (Asia/Kolkata). Known projects: {projects or 'none'}.
Message: {source!r}

Return ONLY JSON: {{"tasks":[{{"title":"short verb-first English title","project":"name or null","due":"ISO datetime or null","priority":"HIGH|MEDIUM|LOW","category":"WORK|PERSONAL|FINANCE|LEARNING"}}]}}
Rules:
- One entry per distinct action. Do not split one action into pieces.
- Fix typos, drop filler ("I need to", "also"). Title is the action only.
- project: only if the user NAMED it ("for the Dayflow project"). "this project"/"a new project" => null.
- due: only if a date/time was stated, else null. Never guess one.
- category WORK for project/client/code/deploy items.""",
            temperature=0.1,
            timeout=25,
        )
        raw = data.get("tasks") if isinstance(data, dict) else None
        if isinstance(raw, list):
            for t in raw[:8]:
                if not isinstance(t, dict) or not str(t.get("title") or "").strip():
                    continue
                due = None
                if t.get("due"):
                    from api.assistant_service import _parse_due_datetime

                    d = _parse_due_datetime(str(t["due"]))
                    due = d.isoformat() if d else None
                proj = t.get("project")
                items.append(
                    {
                        "title": str(t["title"]).strip()[:255],
                        "project": (str(proj).strip()[:60] if proj and str(proj).lower() != "null" else None),
                        "due": due,
                        "priority": str(t.get("priority") or "MEDIUM").upper(),
                        "category": str(t.get("category") or "").upper() or None,
                    }
                )
    if not items:
        items = _heuristic_items(source)
    return items


def _missing_for(item: dict[str, Any]) -> list[str]:
    missing = []
    if not item.get("due"):
        missing.append("timeline")
    title = item.get("title") or ""
    # "Start a new project" IS the project — it doesn't need a project name.
    starts_project = bool(
        re.search(
            r"\b(start|create|begin|launch|kick ?off|plan|set ?up)\b.{0,25}\bproject\b",
            title,
            re.I,
        )
    )
    projectish = not starts_project and (
        item.get("category") == "WORK" or bool(PROJECTISH_RE.search(title))
    )
    if projectish and not item.get("project"):
        missing.append("project")
    return missing


def _specs(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    specs = []
    for it in items:
        project = (it.get("project") or "").strip()
        category = it.get("category")
        if category not in ("WORK", "PERSONAL", "FINANCE", "LEARNING"):
            category = "WORK" if project or PROJECTISH_RE.search(it["title"]) else "PERSONAL"
        priority = it.get("priority") if it.get("priority") in ("HIGH", "MEDIUM", "LOW") else "MEDIUM"
        specs.append(
            {
                "title": it["title"],
                "description": f"Project: {project}" if project else "",
                "category": category,
                "priority": priority,
                "dueDate": it.get("due"),
                "tags": [f"project:{project}"] if project else [],
            }
        )
    return specs


def _titles_block(items: list[dict[str, Any]]) -> str:
    if len(items) == 1:
        return f"“{items[0]['title']}”"
    return "\n".join(f"{i}. {it['title']}" for i, it in enumerate(items, 1))


def _question(items: list[dict[str, Any]], user, *, round_no: int) -> str:
    need_project = any("project" in _missing_for(i) for i in items)
    need_time = any("timeline" in _missing_for(i) for i in items)
    projects = known_projects(user)

    if len(items) == 1:
        head = f"Got it — {_titles_block(items)}. Before I save it:"
    else:
        head = f"Got it — {len(items)} things:\n{_titles_block(items)}\nBefore I save them:"

    asks = []
    if need_project:
        hint = f" (e.g. {', '.join(projects[:3])})" if projects else ""
        target = next(i for i in items if "project" in _missing_for(i))
        subject = "it" if len(items) == 1 else f"“{target['title']}”"
        asks.append(f"which project is {subject} for{hint}")
    if need_time:
        asks.append("what's the timeline / deadline")
    joined = " and ".join(asks)
    q = joined[:1].upper() + joined[1:] + "?"  # keep the task title's own casing
    tail = " Say “no deadline” and I’ll save it as-is, or “cancel” to drop it."
    if round_no >= 1:
        head = "Almost there — " + head[0].lower() + head[1:]
    return f"{head}\n{q}{tail}"


# ── public API ─────────────────────────────────────────────────────────────


def _create(items: list[dict[str, Any]], *, user, source: str) -> dict[str, Any]:
    from api.assistant_service import _create_tasks_from_specs
    from api.serializers import TaskSerializer

    created = _create_tasks_from_specs(_specs(items), user=user, source_message=source)
    if not created:
        return {
            "ok": False,
            "user_message": "I couldn’t save that — nothing was added. Try again?",
            "response_type": "error",
        }
    data = TaskSerializer(created, many=True).data
    lines = []
    for t, it in zip(created, items):
        bits = [f"“{t.title}”"]
        if it.get("project"):
            bits.append(f"project {it['project']}")
        if t.due_date:
            bits.append("due " + timezone.localtime(t.due_date).strftime("%a %d %b"))
        lines.append(" · ".join(bits))
    msg = "Done — added to your tasks:\n" + "\n".join(f"• {l}" for l in lines)
    return {
        "ok": True,
        "user_message": msg,
        "response_type": "task_confirmation",
        "data": {"tasks": data, "task": data[0], "count": len(created)},
        "actions": [{"type": "open_task", "label": "View task", "target_id": created[0].id}],
        "tasks": data,
        "tasksCreated": True,
        "task": data[0],
        "count": len(created),
        "side_effects": [f"Created task #{t.id}: {t.title}" for t in created],
        "undo": {"kind": "delete_task", "id": created[0].id, "ids": [t.id for t in created]},
    }


def _clear_pending(user) -> None:
    NivaPendingAction.objects.filter(user=user, kind=KIND).delete()


def start_intake(*, user, message: str, history: list | None = None) -> dict[str, Any]:
    """Entry point from the task_create tool (implicit or explicit, not UI-forced)."""
    items = plan_tasks(message, user=user, history=history)
    if not items:
        return {
            "ok": False,
            "user_message": "What should the task be? Tell me what you need to do and I’ll set it up.",
            "response_type": "clarification",
        }
    if not any(_missing_for(i) for i in items):
        _clear_pending(user)
        return _create(items, user=user, source=message)

    _clear_pending(user)
    NivaPendingAction.objects.create(
        user=user, kind=KIND, payload={"items": items, "source": message, "round": 0}
    )
    return {
        "ok": True,
        "user_message": _question(items, user, round_no=0),
        "response_type": "clarification",
        "data": {"pending": True, "items": items},
        "tasksCreated": False,
    }


def _active_pending(user) -> NivaPendingAction | None:
    cutoff = timezone.now() - timedelta(minutes=PENDING_TTL_MINUTES)
    return (
        NivaPendingAction.objects.filter(user=user, kind=KIND, created_at__gte=cutoff)
        .order_by("-created_at")
        .first()
    )


def _extract_answer(message: str, *, wants_project: bool) -> dict[str, Any]:
    """Pull project/due/skip out of the user's reply."""
    skip = bool(SKIP_RE.search(message))
    due = None if skip else parse_due(message)
    project = None
    if wants_project and not skip:
        stripped = DATE_PHRASE_RE.sub(" ", message)
        stripped = re.sub(
            r"\b(project|it'?s|its|it is|for|the|my|is|called|named|and|deadline|timeline|"
            r"time ?line|due|please|ok|okay|yes|yeah)\b",
            " ",
            stripped,
            flags=re.I,
        )
        stripped = re.sub(r"[^\w\- ]+", " ", stripped)
        stripped = re.sub(r"\s+", " ", stripped).strip()
        if 0 < len(stripped.split()) <= 4 and len(stripped) <= 40:
            project = stripped
    return {"skip": skip, "due": due, "project": project}


def handle_pending(*, user, message: str) -> dict[str, Any] | None:
    """If Niva is waiting on project/deadline, consume this message. Else None."""
    pending = _active_pending(user)
    if not pending:
        return None
    text = (message or "").strip()
    if not text:
        return None

    if CANCEL_RE.search(text):
        _clear_pending(user)
        return {
            "ok": True,
            "user_message": "No problem — I didn’t add anything.",
            "response_type": "text",
        }

    payload = pending.payload or {}
    items: list[dict[str, Any]] = payload.get("items") or []
    round_no = int(payload.get("round") or 0)
    wants_project = any("project" in _missing_for(i) for i in items)

    words = text.split()
    answer = _extract_answer(text, wants_project=wants_project)
    new_topic = bool(NEW_TOPIC_RE.search(text))
    looks_like_answer = (
        answer["skip"]
        or answer["due"] is not None
        or (not new_topic and (answer["project"] is not None or (len(words) <= 4 and "?" not in text)))
    )
    # We only asked for a deadline and got neither a date nor "no deadline" → it's something else.
    if not wants_project and answer["due"] is None and not answer["skip"]:
        looks_like_answer = False
    # A long / question-like message is a new topic: drop the draft and let normal routing run.
    if not looks_like_answer or ("?" in text and not answer["skip"] and answer["due"] is None):
        _clear_pending(user)
        return None

    # A bare short word with no date → treat as project name when we asked for one.
    if wants_project and answer["project"] is None and not answer["skip"] and len(words) <= 4:
        bare = re.sub(r"[^\w\- ]+", " ", text).strip()
        if bare and answer["due"] is None:
            answer["project"] = bare[:40]

    for it in items:
        if answer["due"] is not None and not it.get("due"):
            it["due"] = answer["due"].isoformat()
        if answer["project"] and not it.get("project") and "project" in _missing_for(it):
            it["project"] = answer["project"]

    still_missing = [i for i in items if _missing_for(i)]
    if answer["skip"] or not still_missing or round_no + 1 >= MAX_ROUNDS:
        _clear_pending(user)
        return _create(items, user=user, source=payload.get("source") or text)

    pending.payload = {**payload, "items": items, "round": round_no + 1}
    pending.save(update_fields=["payload"])
    return {
        "ok": True,
        "user_message": _question(items, user, round_no=round_no + 1),
        "response_type": "clarification",
        "data": {"pending": True, "items": items},
        "tasksCreated": False,
    }
