"""Bounded plan-act-observe runner for Niva 3.0."""

from __future__ import annotations

import re
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable

from django.utils import timezone

from api.niva.permissions import check_tool_permission, policy_for
from api.niva.services.agent.budget import AgentBudget, user_within_daily_agent_cap
from api.niva.services.agent.planner import is_complex, plan_next
from api.niva.services.agent.scratchpad import Scratchpad
from api.niva.services.audit.log import record_audit
from api.niva.services.autonomy.levels import effective_level
from api.niva.services.companion import apply_companion_tone
from api.niva.services.language import localize_reply
from api.niva.services.workflow import run_tool

TOOL_PROGRESS_LABELS: dict[str, str] = {
    "task_list": "Checking your tasks",
    "task_create": "Saving task",
    "task_complete": "Updating task",
    "task_update": "Updating task",
    "habit_get_today": "Checking today's habits",
    "goal_get_active": "Reading your goals",
    "memory_search": "Checking your saved memories",
    "memory_save": "Saving to memory",
    "spending_summary": "Reading your spending summary",
    "list_transactions": "Checking recent transactions",
    "budget_status": "Checking budget status",
    "finance_coach": "Analyzing your budget",
    "calendar_list": "Checking your calendar",
    "calendar_find_free": "Finding open time slots",
    "calendar_conflicts": "Checking calendar conflicts",
    "gmail_list_needs_reply": "Checking emails needing reply",
    "web_search": "Searching live sources",
    "news_search": "Checking latest news",
    "project_search": "Looking up Dayflow screens",
    "entity_lookup": "Checking saved people & projects",
}


def progress_label_for(tool: str) -> str:
    return TOOL_PROGRESS_LABELS.get(tool, f"Running {tool.replace('_', ' ')}")


def _is_read_tool(tool: str) -> bool:
    pol = policy_for(tool) or {}
    return pol.get("effect") == "read"


def _is_external_tool(tool: str) -> bool:
    pol = policy_for(tool) or {}
    return pol.get("effect") == "external" or pol.get("risk") == "external"


def _is_write_tool(tool: str) -> bool:
    pol = policy_for(tool) or {}
    return pol.get("effect") in ("write", "destructive")


def _persist_step(run_obj, step) -> None:
    if run_obj is None:
        return
    try:
        from api.models import NivaAgentStep

        NivaAgentStep.objects.create(
            run=run_obj,
            index=step.index,
            thought_summary=step.thought_summary[:240],
            tool=step.tool[:64],
            args=step.args,
            result_digest=step.result_digest[:400],
            ok=step.ok,
            cost_tokens=step.cost_tokens,
            elapsed_ms=step.elapsed_ms,
        )
    except Exception:
        pass


def _execute_one(
    user,
    tool: str,
    args: dict[str, Any],
    *,
    message: str,
    route: dict[str, Any],
    saw_untrusted: bool,
    run_obj=None,
    channel: str = "web",
) -> dict[str, Any]:
    from api.niva.services.tools import TOOL_HANDLERS

    handler = TOOL_HANDLERS.get(tool)
    step_intent = dict(route)
    step_intent["entities"] = {**(route.get("entities") or {}), **(args or {})}
    step_intent["_saw_untrusted"] = saw_untrusted
    step_intent["_in_agent_loop"] = True
    step_intent["_run_obj"] = run_obj
    step_intent["_channel"] = channel
    res = run_tool(
        tool,
        handler=handler,
        user=user,
        message=message,
        intent=step_intent,
        args=args or {},
    )
    return res


def pause_for_user(
    user,
    pad: Scratchpad,
    ask_args: dict[str, Any],
    *,
    route: dict[str, Any],
    run_obj=None,
) -> dict[str, Any]:
    from api.models import NivaPendingAction

    question = str((ask_args or {}).get("question") or "Could you clarify before I continue?").strip()
    options = [str(o) for o in ((ask_args or {}).get("options") or []) if o][:5]
    if run_obj is not None:
        run_obj.status = "paused"
        run_obj.stop_reason = "ask_user"
        run_obj.steps_taken = len(pad.steps)
        run_obj.writes_taken = pad.writes_taken
        run_obj.tokens_used = pad.tokens_used
        run_obj.save(update_fields=["status", "stop_reason", "steps_taken", "writes_taken", "tokens_used"])

    NivaPendingAction.objects.create(
        user=user,
        kind="agent_resume",
        payload={
            "run_id": getattr(run_obj, "id", None),
            "question": question,
            "options": options,
            "scratchpad": pad.to_state(),
            "route": {
                "primary_intent": route.get("primary_intent"),
                "reply_language": route.get("reply_language"),
                "tools_required": list(route.get("tools_required") or []),
            },
        },
    )
    return {
        "success": True,
        "reply": question,
        "response": question,
        "intent": route.get("primary_intent") or "agent.clarify",
        "response_type": "clarification",
        "data": {"options": options, "run_id": getattr(run_obj, "id", None)},
        "actions": [{"type": "reply_option", "label": opt} for opt in options],
        "sources": [],
        "tasksCreated": False,
        "tasks": [],
        "assistant": "Niva",
        "metadata": {"used_agent_loop": True, "paused": True, "run_id": getattr(run_obj, "id", None)},
    }


def synthesize(
    user,
    pad: Scratchpad,
    *,
    reason: str,
    route: dict[str, Any],
    draft: str = "",
    run_obj=None,
    start_mono: float | None = None,
) -> dict[str, Any]:
    """Compose the final response strictly from verified scratchpad steps."""
    del user
    lines: list[str] = []
    # The planner's finish text is a proposal, not evidence. Report the actual
    # tool responses, including all failures, rather than trusting its claims.
    for step, result in zip(pad.steps, pad.raw_results):
        if step.ok:
            message = str(result.get("user_message") or step.result_digest).strip()
            if step.source_trust == "external":
                from api.niva.services.agent.scratchpad import sanitize_untrusted

                message = sanitize_untrusted(message, max_len=max(1200, len(message) + 1))
            if message:
                lines.append(message)

    failed = [s for s in pad.steps if not s.ok]
    if failed:
        lines.append(
            "What didn't complete: " + "; ".join(f"{s.tool} ({s.result_digest[:120]})" for s in failed[:3])
        )
    if reason in ("max_steps", "max_wall_ms", "max_tokens", "max_external_calls", "write_limit", "stalled"):
        lines.append(f"(Stopped early: {reason.replace('_', ' ')}.)")
    if pad.writes_taken > 0:
        wrote = [f"• {s.tool}: {s.result_digest[:100]}" for s in pad.steps if s.ok and _is_write_tool(s.tool)]
        if wrote:
            lines.append("What I did:\n" + "\n".join(wrote))

    reply = "\n\n".join(p for p in lines if p).strip() or "I couldn't gather enough verified data to answer that."
    reply = apply_companion_tone(reply, mood=route.get("mood") or "neutral", preserve_facts=True)
    reply = localize_reply(
        reply,
        reply_language=route.get("reply_language") or "en",
        user_message=route.get("_original_message") or pad.goal,
        preserve_facts=True,
    )

    elapsed = int((time.monotonic() - start_mono) * 1000) if start_mono else 0
    if run_obj is not None:
        run_obj.status = "cancelled" if reason == "cancelled" else "completed"
        run_obj.stop_reason = reason
        run_obj.steps_taken = len(pad.steps)
        run_obj.writes_taken = pad.writes_taken
        run_obj.tokens_used = pad.tokens_used
        run_obj.elapsed_ms = elapsed
        run_obj.finished_at = timezone.now()
        run_obj.save()

    sources = []
    successful = [raw for raw in pad.raw_results if raw.get("ok") is True and raw.get("verified") is not False]
    for raw in successful:
        for s in raw.get("sources") or []:
            if isinstance(s, dict) and s not in sources:
                sources.append(s)

    return {
        "success": True,
        "reply": reply,
        "response": reply,
        "intent": route.get("primary_intent") or "agent.run",
        "response_type": "agent_plan" if pad.steps else "text",
        "data": {
            "run_id": getattr(run_obj, "id", None),
            "stop_reason": reason,
            "steps": [
                {"tool": s.tool, "ok": s.ok, "digest": s.result_digest[:140]}
                for s in pad.steps
            ],
        },
        "actions": [],
        "sources": sources[:6],
        "tasksCreated": any(raw.get("tasksCreated") for raw in successful),
        "tasks": [task for raw in successful for task in (raw.get("tasks") or [])],
        "memoriesSaved": [memory for raw in successful for memory in (raw.get("memoriesSaved") or [])],
        "assistant": "Niva",
        "metadata": {
            "used_tools": bool(pad.steps),
            "used_agent_loop": True,
            "run_id": getattr(run_obj, "id", None),
            "stop_reason": reason,
            "tokens_used": pad.tokens_used,
            "writes_taken": pad.writes_taken,
            "mutated": pad.writes_taken > 0,
            "partial_failure": bool(failed),
        },
    }


def run_agent(
    user,
    message: str,
    route: dict[str, Any],
    history: list[dict[str, str]] | None = None,
    *,
    budget: AgentBudget | None = None,
    channel: str = "web",
    on_progress: Callable[[str], None] | None = None,
    resume_pad: Scratchpad | None = None,
    run_obj=None,
) -> dict[str, Any]:
    """Execute a bounded plan-act-observe loop with strict permission & budget gates."""
    from api.models import NivaAgentRun

    budget = budget or AgentBudget.from_env()
    if not user_within_daily_agent_cap(user):
        return {
            "success": True,
            "reply": "I've reached today's multi-step reasoning token allowance. I can still answer quick single-step questions.",
            "response": "I've reached today's multi-step reasoning token allowance. I can still answer quick single-step questions.",
            "intent": route.get("primary_intent") or "agent.budget",
            "response_type": "text",
            "tasksCreated": False,
            "tasks": [],
            "assistant": "Niva",
        }

    pad = resume_pad or Scratchpad(goal=message)
    if run_obj is None and user is not None and getattr(user, "is_authenticated", False):
        run_obj = NivaAgentRun.objects.create(user=user, goal=message[:2000], channel=channel[:24])

    start = time.monotonic()
    for _ in range(budget.max_steps):
        if run_obj is not None:
            run_obj.refresh_from_db(fields=["cancel_requested"])
            if run_obj.cancel_requested:
                return synthesize(user, pad, reason="cancelled", route=route, run_obj=run_obj, start_mono=start)

        reason = budget.exceeded_reason(pad, start)
        if reason:
            return synthesize(user, pad, reason=reason, route=route, run_obj=run_obj, start_mono=start)

        decision = plan_next(user, pad, route, history)
        pad.tokens_used += decision.tokens_est

        if decision.tool == "finish":
            return synthesize(
                user,
                pad,
                reason="done",
                route=route,
                draft=str((decision.args or {}).get("answer") or ""),
                run_obj=run_obj,
                start_mono=start,
            )

        if decision.tool == "ask_user":
            return pause_for_user(user, pad, decision.args, route=route, run_obj=run_obj)

        if decision.tool == "note_to_self":
            note = str((decision.args or {}).get("note") or "").strip()
            if note:
                pad.notes.append(note[:240])
            continue

        # Parallel read batch (cap 3)
        if decision.parallel_reads and all(_is_read_tool(p["tool"]) for p in decision.parallel_reads):
            batch = decision.parallel_reads[:3]
            if on_progress:
                for p in batch:
                    on_progress(progress_label_for(p["tool"]))
            t_batch = time.monotonic()
            from django.db import connection, connections

            def _run_batch_item(item: dict[str, Any]) -> dict[str, Any]:
                try:
                    return _execute_one(
                        user,
                        item["tool"],
                        item.get("args") or {},
                        message=message,
                        route=route,
                        saw_untrusted=pad.saw_untrusted,
                        run_obj=run_obj,
                        channel=channel,
                    )
                finally:
                    if not connection.in_atomic_block:
                        connections.close_all()

            if connection.in_atomic_block or len(batch) <= 1:
                results = [_run_batch_item(p) for p in batch]
            else:
                with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                    futs = [pool.submit(_run_batch_item, p) for p in batch]
                    results = [f.result() for f in futs]
            elapsed = int((time.monotonic() - t_batch) * 1000)
            for p, res in zip(batch, results):
                idx = len(pad.steps)
                step = pad.add(
                    idx,
                    thought_summary=decision.thought_summary,
                    tool=p["tool"],
                    args=p.get("args") or {},
                    result=res,
                    elapsed_ms=elapsed,
                    is_external=_is_external_tool(p["tool"]),
                    is_write=False,
                )
                _persist_step(run_obj, step)
            continue

        if pad.stalled(decision.tool, decision.args):
            return synthesize(user, pad, reason="stalled", route=route, run_obj=run_obj, start_mono=start)

        is_write = _is_write_tool(decision.tool)
        if is_write and pad.writes_taken >= budget.max_writes:
            return pause_for_user(
                user,
                pad,
                {
                    "question": f"I've already made {pad.writes_taken} changes. Confirm if you want me to run {decision.tool} too.",
                    "options": ["Yes, go ahead", "Stop here"],
                },
                route=route,
                run_obj=run_obj,
            )

        if on_progress:
            on_progress(progress_label_for(decision.tool))
        if run_obj is not None:
            evs = list(run_obj.progress_events or [])
            evs.append({"step": len(pad.steps), "label": progress_label_for(decision.tool), "tool": decision.tool})
            run_obj.progress_events = evs[-20:]
            run_obj.save(update_fields=["progress_events"])

        t0 = time.monotonic()
        res = _execute_one(
            user,
            decision.tool,
            decision.args,
            message=message,
            route=route,
            saw_untrusted=pad.saw_untrusted,
            run_obj=run_obj,
            channel=channel,
        )
        elapsed = int((time.monotonic() - t0) * 1000)
        idx = len(pad.steps)
        step = pad.add(
            idx,
            thought_summary=decision.thought_summary,
            tool=decision.tool,
            args=decision.args,
            result=res,
            elapsed_ms=elapsed,
            is_external=_is_external_tool(decision.tool),
            is_write=is_write,
        )
        _persist_step(run_obj, step)

        if pad.repeated_failure(decision.tool):
            return synthesize(user, pad, reason="tool_failure", route=route, run_obj=run_obj, start_mono=start)

    return synthesize(user, pad, reason="max_steps", route=route, run_obj=run_obj, start_mono=start)


def resume_agent_run(user, pending_action, message: str, *, channel: str = "web") -> dict[str, Any]:
    """Resume a paused ``agent_resume`` pending action with user's reply."""
    payload = pending_action.payload or {}
    pad = Scratchpad.from_state(payload.get("scratchpad") or {"goal": message})
    pad.notes.append(f"User clarified: {message[:200]}")
    route = dict(payload.get("route") or {})
    route["_original_message"] = message
    if re.search(r"^\s*(yes|yeah|yep|ok|okay|confirm|go ahead|do it)\b", message or "", re.I):
        route["confirmed"] = True
        route["permission_confirmed"] = True
    run_obj = None
    run_id = payload.get("run_id")
    if run_id:
        from api.models import NivaAgentRun

        run_obj = NivaAgentRun.objects.filter(id=run_id, user=user).first()
    pending_action.delete()
    return run_agent(user, pad.goal, route, resume_pad=pad, run_obj=run_obj, channel=channel)


__all__ = ["AgentBudget", "Scratchpad", "is_complex", "resume_agent_run", "run_agent"]
