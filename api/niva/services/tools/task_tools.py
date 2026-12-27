"""Verified task tools — Django is source of truth."""

from __future__ import annotations

import re
from typing import Any

from django.utils import timezone

from api.models import Task, TaskStatus
from api.serializers import TaskSerializer


def task_create(
    *,
    user,
    message: str,
    intent: dict[str, Any],
    draft_task: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from api.assistant_service import _create_tasks_from_specs

    # UI "Add as task" button passes a ready draft — save it directly.
    # Everything else goes through intake: Niva asks for project / deadline first.
    if not (draft_task and isinstance(draft_task, dict) and draft_task.get("title")):
        from api.niva.services.task_intake import start_intake

        return start_intake(
            user=user, message=message, history=intent.get("_history") or []
        )

    specs = [draft_task]
    created = _create_tasks_from_specs(specs, user=user, source_message=message)
    if not created:
        return {
            "ok": False,
            "user_message": "I couldn’t save that task. It hasn’t been added yet — try again.",
            "response_type": "error",
        }
    titles = ", ".join(f"“{t.title}”" for t in created)
    data = TaskSerializer(created, many=True).data
    return {
        "ok": True,
        "user_message": f"Done — added {titles} to your tasks.",
        "response_type": "task_confirmation",
        "data": {"tasks": data, "task": data[0] if data else None, "count": len(created)},
        "actions": [
            {"type": "open_task", "label": "View task", "target_id": created[0].id}
        ],
        "tasks": data,
        "tasksCreated": True,
        "task": data[0],
        "count": len(created),
        "side_effects": [f"Created task #{t.id}: {t.title}" for t in created],
        "undo": {"kind": "delete_task", "id": created[0].id, "ids": [t.id for t in created]},
    }


def task_list(*, user, message: str, intent: dict[str, Any], draft_task=None) -> dict[str, Any]:
    from api.assistant_service import _live_task_snapshot, _tasks_status_reply, get_profile

    snap = _live_task_snapshot(user=user)
    profile = get_profile(user)
    reply = _tasks_status_reply(profile, snap)
    open_tasks = []
    for key in ("overdue", "due_today", "in_progress", "undated", "upcoming"):
        open_tasks.extend(snap.get(key) or [])
    return {
        "ok": True,
        "user_message": reply,
        "response_type": "task_list",
        "data": {"snapshot": snap, "tasks": open_tasks[:20]},
        "actions": [],
        "offerQuickActions": bool(snap.get("open_count")),
    }


_COMPLETE_STOP = {
    "mark", "task", "tasks", "as", "done", "complete", "completed", "finish", "finished",
    "the", "my", "a", "an", "it", "this", "that", "i", "have", "has", "just", "please",
    "is", "was", "to", "off", "tick", "check", "one", "niva", "now", "already",
}


def _best_title_match(tasks, lower_message: str):
    """Pick the open task whose title shares the most meaningful words with the message."""
    import re

    words = {w for w in re.findall(r"[a-z0-9]+", lower_message) if w not in _COMPLETE_STOP and (len(w) > 2 or w.isdigit())}
    if not words:
        return None
    best, best_score, tied = None, 0, False
    for t in tasks:
        title_words = set(re.findall(r"[a-z0-9]+", t.title.lower()))
        score = len(words & title_words)
        if score > best_score:
            best, best_score = t, score
            tied = False
        elif score == best_score:
            tied = True
    return best if best_score >= 1 and not tied else None


def task_complete(*, user, message: str, intent: dict[str, Any], draft_task=None) -> dict[str, Any]:
    qs = list(
        Task.objects.filter(user=user)
        .exclude(status=TaskStatus.DONE)
        .order_by("due_date", "-priority")
    )
    if not qs:
        return {
            "ok": False,
            "user_message": "You don’t have any open tasks to mark complete.",
            "response_type": "text",
        }
    lower = str((intent.get("entities") or {}).get("title_hint") or message or "").lower()
    exact = [t for t in qs if re.search(r"(?<!\w)" + re.escape(t.title.lower()) + r"(?!\w)", lower)]
    target = exact[0] if len(exact) == 1 else None
    if not exact:
        target = _best_title_match(qs, lower)
    if not target:
        names = "\n".join(f"• {t.title}" for t in qs[:5])
        return {
            "ok": False,
            "user_message": f"Which task did you finish? I don’t want to tick off the wrong one.\n{names}",
            "response_type": "clarification",
        }
    prev_status = target.status
    target.status = TaskStatus.DONE
    target.completed_at = timezone.now()
    target.save(update_fields=["status", "completed_at", "updated_at"])
    data = TaskSerializer(target).data
    return {
        "ok": True,
        "user_message": f"Marked “{target.title}” as done.",
        "response_type": "task_confirmation",
        "data": {"task": data},
        "actions": [{"type": "open_task", "label": "View task", "target_id": target.id}],
        "side_effects": [f"Marked task #{target.id} done"],
        "undo": {"kind": "restore_task", "id": target.id, "prev": {"status": prev_status, "completed_at": None}},
    }


def task_update(*, user, message: str, intent: dict[str, Any], draft_task=None) -> dict[str, Any]:
    return {
        "ok": False,
        "user_message": "Tell me which task to change and what to update (title, due date, or priority).",
        "response_type": "clarification",
    }
