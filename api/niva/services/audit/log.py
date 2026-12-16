"""Immutable action audit trail and reversible undo execution."""

from __future__ import annotations

from typing import Any

from django.utils import timezone

from api.niva.services.safety import redact_mapping


def record_audit(
    user,
    *,
    tool: str,
    args: dict[str, Any] | None = None,
    result: dict[str, Any] | None = None,
    run=None,
    channel: str = "web",
    autonomy_level: int = 1,
):
    """Write a redacted ``NivaAuditLog`` entry."""
    if not user or not getattr(user, "is_authenticated", False):
        return None
    from api.models import NivaAuditLog

    res = result or {}
    return NivaAuditLog.objects.create(
        user=user,
        run=run,
        tool=tool[:64],
        args_redacted=redact_mapping(args or {}),
        result_summary=str(res.get("user_message") or "")[:400],
        side_effects=list(res.get("side_effects") or []),
        undo_plan=res.get("undo"),
        channel=channel[:24],
        autonomy_level=int(autonomy_level or 1),
    )


def list_audit(user, *, limit: int = 30) -> list[dict[str, Any]]:
    from api.models import NivaAuditLog

    rows = NivaAuditLog.objects.filter(user=user).order_by("-created_at")[: max(1, min(limit, 100))]
    return [
        {
            "id": r.id,
            "tool": r.tool,
            "args": r.args_redacted,
            "summary": r.result_summary,
            "sideEffects": r.side_effects,
            "undoable": bool(r.undo_plan) and not r.undone,
            "undone": r.undone,
            "channel": r.channel,
            "autonomyLevel": r.autonomy_level,
            "createdAt": timezone.localtime(r.created_at).isoformat(),
        }
        for r in rows
    ]


def execute_undo(user, audit_id: int | None = None) -> dict[str, Any]:
    """Reverse a prior audited write when an ``undo_plan`` is present."""
    from api.models import AssistantMemory, ExternalEvent, NivaAuditLog, Note, Task

    qs = NivaAuditLog.objects.filter(user=user, undone=False).exclude(undo_plan__isnull=True)
    row = qs.filter(id=audit_id).first() if audit_id else qs.first()
    if not row or not isinstance(row.undo_plan, dict):
        return {
            "ok": False,
            "user_message": "There is no undoable action to reverse (external messages cannot be unsent).",
        }

    plan = row.undo_plan
    kind = str(plan.get("kind") or "")
    target_id = plan.get("id")
    changed = False

    if kind == "delete_task" and (target_id or plan.get("ids")):
        ids = [int(x) for x in (plan.get("ids") or [target_id]) if x]
        deleted, _ = Task.objects.filter(user=user, id__in=ids).delete()
        changed = deleted > 0
    elif kind == "restore_task" and target_id:
        t = Task.objects.filter(user=user, id=target_id).first()
        if t and isinstance(plan.get("prev"), dict):
            for k, v in plan["prev"].items():
                if hasattr(t, k):
                    setattr(t, k, v)
            t.save()
            changed = True
    elif kind == "archive_memory" and target_id:
        m = AssistantMemory.objects.filter(user=user, id=target_id).first()
        if m:
            m.is_active = False
            m.status = "archived"
            m.save(update_fields=["is_active", "status", "updated_at"])
            changed = True
    elif kind == "restore_memory" and target_id:
        m = AssistantMemory.objects.filter(user=user, id=target_id).first()
        if m:
            m.is_active = True
            m.status = "active"
            m.save(update_fields=["is_active", "status", "updated_at"])
            changed = True
    elif kind == "delete_note" and target_id:
        deleted, _ = Note.objects.filter(user=user, id=target_id).delete()
        changed = deleted > 0
    elif kind == "delete_external_event" and target_id:
        deleted, _ = ExternalEvent.objects.filter(user=user, id=target_id).delete()
        changed = deleted > 0

    if not changed:
        return {"ok": False, "user_message": f"Could not undo {row.tool}; target record was missing."}

    row.undone = True
    row.undone_at = timezone.now()
    row.save(update_fields=["undone", "undone_at"])
    return {
        "ok": True,
        "user_message": f"Undid {row.tool} ({row.result_summary[:80]}).",
        "data": {"audit_id": row.id, "tool": row.tool},
    }
