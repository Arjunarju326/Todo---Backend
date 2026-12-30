"""Niva v2 orchestrator — intent → context → tools → compose."""

from __future__ import annotations

import re
import time
from typing import Any

from api.niva.prompts import CONVERSATION_RULES, IDENTITY
from api.niva.services.context_builder import build_context
from api.niva.services.conversation_manager import (
    get_or_create_conversation,
    maybe_update_summary,
)
from api.niva.services.function_router import resolve_route
from api.niva.services.planning.planner import build_daily_plan, plan_as_reply, review_day
from api.niva.services.response_composer import compose
from api.niva.services.tool_executor import execute_tools


def process_message(
    message: str,
    *,
    user=None,
    history: list[dict[str, str]] | None = None,
    force_create_task: bool = False,
    draft_task: dict[str, Any] | None = None,
    conversation_id: int | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    intent_for_trace: dict[str, Any] = {}
    try:
        from api.niva.services import llm as _llm

        _stats_before = _llm.snapshot_stats()
    except Exception:
        _stats_before = {}
    try:
        result = _process_message_inner(
            message,
            user=user,
            history=history,
            force_create_task=force_create_task,
            draft_task=draft_task,
            conversation_id=conversation_id,
            intent_for_trace=intent_for_trace,
        )
        from api.niva.services.presentation import protect_public_response

        result = protect_public_response(result)
    except Exception as exc:
        try:
            from api.niva.services.lab.tracer import emit_trace

            emit_trace(
                user=user,
                source="prod",
                message=message or "",
                intent=intent_for_trace,
                result={"success": False},
                latency_ms=int((time.perf_counter() - t0) * 1000),
                error=f"{type(exc).__name__}",
            )
        except Exception:
            pass
        raise

    if isinstance(result, dict):
        try:
            from api.niva.services import llm as _llm

            _stats_after = _llm.snapshot_stats()
            _retries = max(0, int(_stats_after.get("retries", 0)) - int(_stats_before.get("retries", 0)))
            _fallbacks = max(0, int(_stats_after.get("fallbacks", 0)) - int(_stats_before.get("fallbacks", 0)))
            meta = result.setdefault("metadata", {})
            if isinstance(meta, dict):
                meta["llm.retry"] = _retries
                meta["llm.fallback"] = _fallbacks
        except Exception:
            pass

    try:
        from api.niva.services.usage import record_usage

        record_usage(user, kind="chat", amount=1)
        approx = max(1, len(message or "") // 4)
        reply = ""
        if isinstance(result, dict):
            reply = str(result.get("reply") or result.get("response") or "")
        approx += max(0, len(reply) // 4)
        record_usage(user, kind="tokens", amount=0, approx_tokens=approx)
    except Exception:
        pass

    try:
        from api.niva.services.lab.tracer import emit_trace, tracing_enabled

        if tracing_enabled():
            mem_n = 0
            meta = result.get("metadata") if isinstance(result, dict) else None
            if isinstance(meta, dict) and meta.get("used_memory"):
                mem_n = 1
            search_n = 1 if (isinstance(result, dict) and result.get("webSearch")) else 0
            emit_trace(
                user=user,
                source="prod",
                message=message or "",
                intent=intent_for_trace,
                result=result if isinstance(result, dict) else {},
                latency_ms=int((time.perf_counter() - t0) * 1000),
                memory_count=mem_n,
                search_count=search_n,
            )
    except Exception:
        pass
    return result


_COMPOUND_RE = re.compile(
    r"^(?P<q>[^?]{6,200}\?)\s*(?:(?:and|also|oh and|btw|and also|plus)[,\s]+)?"
    r"(?P<t>(?:please\s+)?(?:add|remind me|create|make)\b.{3,200})$",
    re.I | re.S,
)


def _split_question_and_task(message: str) -> tuple[str, str] | None:
    """Split 'question? also add <task>' into its two parts (else None)."""
    m = _COMPOUND_RE.match((message or "").strip())
    if not m:
        return None
    return m.group("q").strip(), m.group("t").strip()


def _process_message_inner(
    message: str,
    *,
    user=None,
    history: list[dict[str, str]] | None = None,
    force_create_task: bool = False,
    draft_task: dict[str, Any] | None = None,
    conversation_id: int | None = None,
    intent_for_trace: dict[str, Any] | None = None,
) -> dict[str, Any]:
    from api.assistant_service import (
        ASSISTANT_NAME,
        _crisis_reply,
        _is_crisis_message,
        _is_small_talk,
        _who_am_i_reply,
        _live_task_snapshot,
        chat_message as legacy_chat,
        get_profile,
    )

    message = (message or "").strip()
    history = history or []
    if not message and not (force_create_task and draft_task):
        return {"success": False, "error": "Message is required"}

    profile = get_profile(user)

    if _is_crisis_message(message) and not force_create_task:
        return {
            "success": True,
            "reply": _crisis_reply(profile["user_name"]),
            "response": _crisis_reply(profile["user_name"]),
            "intent": "crisis",
            "response_type": "text",
            "tasksCreated": False,
            "tasks": [],
            "assistant": ASSISTANT_NAME,
        }

    if not force_create_task:
        from api.niva.services.presentation import avatar_reply

        media = avatar_reply(message)
        if media is not None:
            return _finalize(media, user, message, history, conversation_id)

    # Resume a paused bounded agent run if waiting on ask_user
    if user is not None and not force_create_task:
        resumed = _consume_pending_agent_answer(message, user=user)
        if resumed is not None:
            return _finalize(resumed, user, message, history, conversation_id)

    # Niva asked for a project / deadline last turn — this message is probably the answer.
    if user is not None and not force_create_task:
        answered = _consume_pending_task_answer(
            message, user=user, history=history, profile=profile
        )
        if answered is not None:
            return _finalize(answered, user, message, history, conversation_id)

    # "What's the capital of France? also add milk to my list" → answer AND start the task.
    compound = _split_question_and_task(message) if user is not None and not force_create_task else None
    if compound:
        question, task_part = compound
        first = _process_message_inner(
            question, user=user, history=history, conversation_id=conversation_id,
            intent_for_trace=intent_for_trace,
        )
        if isinstance(first, dict) and first.get("success") and not first.get("tasksCreated"):
            from api.niva.services.task_intake import start_intake

            try:
                intake = start_intake(user=user, message=task_part, history=history)
            except Exception:
                intake = None
            if intake and intake.get("user_message"):
                extra = intake["user_message"]
                first["reply"] = f"{first.get('reply', '').rstrip()}\n\n{extra}"
                first["response"] = first["reply"]
                if intake.get("tasksCreated"):
                    first["tasksCreated"] = True
                    first["tasks"] = intake.get("tasks") or []
                return first
            return first

    intent = resolve_route(
        message,
        user=user,
        history=history,
        force_create_task=force_create_task,
    )
    intent["_history"] = history
    try:
        from api.niva.services.companion import detect_mood

        intent["mood"] = detect_mood(message)
    except Exception:
        intent["mood"] = "neutral"
    if intent_for_trace is not None:
        intent_for_trace.clear()
        intent_for_trace.update(
            {
                "primary_intent": intent.get("primary_intent"),
                "confidence": intent.get("confidence"),
                "tools_required": list(intent.get("tools_required") or []),
                "routing": intent.get("routing"),
                "tool_plan": intent.get("tool_plan") or [],
                "router_latency_ms": intent.get("router_latency_ms"),
                "lang": intent.get("lang"),
                "reply_language": intent.get("reply_language"),
                "normalized_english_query": intent.get("normalized_english_query"),
            }
        )
    primary = intent["primary_intent"]

    snap = {}
    try:
        snap = _live_task_snapshot(user=user)
    except Exception:
        snap = {}

    # Fast identity path — no dumps
    if primary == "profile.identity":
        reply = _who_am_i_reply(profile, user=user)
        ctx = build_context(
            user=user,
            message=message,
            history=history,
            intent=intent,
            profile=profile,
            task_snapshot={},
        )
        out = compose(
            intent=intent,
            context=ctx,
            draft_reply=reply,
            profile=profile,
        )
        return _finalize(out, user, message, history, conversation_id)

    # Niva 3.0 specialist routes & complexity gate
    from api.niva.flags import user_flag

    if primary == "advice.options" and user_flag(user, "NIVA_ADVISOR"):
        from api.niva.services.advisor.options import run_advisor

        adv = run_advisor(message, user=user)
        if adv.get("ok"):
            out = compose(intent=intent, context={}, tool_results=[adv], profile=profile)
            out["tasksCreated"] = False
            out["tasks"] = []
            return _finalize(out, user, message, history, conversation_id)

    if primary == "research.deep" and user_flag(user, "NIVA_DEEP_RESEARCH"):
        from api.niva.services.research.pipeline import run_research

        res_out = run_research(message, user=user, allow_background=True)
        if res_out.get("ok"):
            out = compose(intent=intent, context={}, tool_results=[res_out], profile=profile)
            out["webSearch"] = True
            out["tasksCreated"] = False
            out["tasks"] = []
            return _finalize(out, user, message, history, conversation_id)

    if user_flag(user, "NIVA_AGENT_LOOP") and not force_create_task:
        from api.niva.services.agent import run_agent
        from api.niva.services.agent.planner import complexity_decision

        gate_complex, gate_reason = complexity_decision(intent, message, history)
        gate_decision = "agent_loop" if gate_complex else "fast_path"
        intent["gate_decision"] = gate_decision
        intent["gate_reason"] = gate_reason
        if intent_for_trace is not None:
            intent_for_trace["gate_decision"] = gate_decision
            intent_for_trace["gate_reason"] = gate_reason
        if gate_complex:
            agent_out = run_agent(user, message, intent, history)
            if isinstance(agent_out.get("metadata"), dict):
                agent_out["metadata"]["gate_decision"] = gate_decision
                agent_out["metadata"]["gate_reason"] = gate_reason
            return _finalize(agent_out, user, message, history, conversation_id)

    # Daily plan / review — fast-path real data tools
    if primary == "day.plan":
        from api.niva.services.companion import apply_companion_tone, shrink_plan_for_mood

        minutes = (intent.get("entities") or {}).get("available_minutes")
        plan = build_daily_plan(user, available_minutes=minutes, message=message)
        plan = shrink_plan_for_mood(plan, intent.get("mood") or "neutral")
        reply = plan_as_reply(plan, user_name=profile.get("user_name") or "there")
        reply = apply_companion_tone(
            reply,
            mood=intent.get("mood") or "neutral",
            profile=profile,
        )
        out = {
            "success": True,
            "reply": reply,
            "response": reply,
            "intent": "day.plan",
            "response_type": "daily_plan",
            "data": plan,
            "actions": [],
            "sources": [],
            "tasksCreated": False,
            "tasks": [],
            "assistant": ASSISTANT_NAME,
            "metadata": {
                "used_tools": True,
                "mood": intent.get("mood"),
                "gate_decision": intent.get("gate_decision"),
                "gate_reason": intent.get("gate_reason"),
            },
        }
        return _finalize(out, user, message, history, conversation_id)

    if primary == "day.review":
        from api.niva.services.companion import apply_companion_tone, build_evening_checkin

        evening = build_evening_checkin(user, profile=profile)
        reply = apply_companion_tone(
            evening.get("reply") or review_day(user).get("reply") or "",
            mood=intent.get("mood") or "neutral",
            profile=profile,
        )
        out = {
            "success": True,
            "reply": reply,
            "response": reply,
            "intent": "day.review",
            "response_type": evening.get("response_type") or "daily_review",
            "data": evening.get("data") or {},
            "actions": [],
            "sources": [],
            "tasksCreated": False,
            "tasks": [],
            "assistant": ASSISTANT_NAME,
            "metadata": {"mood": intent.get("mood")},
        }
        return _finalize(out, user, message, history, conversation_id)

    if primary == "companion.weekly":
        from api.niva.services.companion import apply_companion_tone, build_weekly_review

        weekly = build_weekly_review(user, profile=profile)
        reply = apply_companion_tone(
            weekly.get("reply") or "",
            mood=intent.get("mood") or "neutral",
            profile=profile,
        )
        out = {
            "success": True,
            "reply": reply,
            "response": reply,
            "intent": "companion.weekly",
            "response_type": "weekly_review",
            "data": weekly.get("data") or {},
            "actions": [],
            "sources": [],
            "tasksCreated": False,
            "tasks": [],
            "assistant": ASSISTANT_NAME,
        }
        return _finalize(out, user, message, history, conversation_id)

    if primary == "companion.morning":
        from api.niva.services.companion import apply_companion_tone, build_morning_checkin

        morning = build_morning_checkin(user, profile=profile)
        reply = apply_companion_tone(
            morning.get("reply") or "",
            mood=intent.get("mood") or "neutral",
            profile=profile,
        )
        out = {
            "success": True,
            "reply": reply,
            "response": reply,
            "intent": "companion.morning",
            "response_type": "companion_morning",
            "data": morning.get("data") or {},
            "actions": [],
            "sources": [],
            "tasksCreated": False,
            "tasks": [],
            "assistant": ASSISTANT_NAME,
        }
        return _finalize(out, user, message, history, conversation_id)

    tool_plan = list(intent.get("tool_plan") or [])
    tool_names = list(intent.get("tools_required") or [])
    tool_results = execute_tools(
        tool_names,
        user=user,
        message=message,
        intent=intent,
        draft_task=draft_task,
        tool_plan=tool_plan or None,
    )
    if intent_for_trace is not None:
        intent_for_trace["tool_call_log"] = list(intent.get("_tool_call_log") or [])

    # Hard rule: if a tool failed and that was the only answer path, say so — never "Done"
    failed_only = (
        tool_results
        and all(not r.get("ok") for r in tool_results)
        and any(r.get("user_message") for r in tool_results)
    )
    if failed_only:
        msg = next(
            (r.get("user_message") for r in tool_results if r.get("user_message")),
            "That action didn’t complete. Nothing was changed.",
        )
        fail_rtype = next(
            (r.get("response_type") for r in tool_results if r.get("response_type") in ("clarification", "permission_confirmation")),
            "error",
        )
        out = {
            "success": True,
            "reply": msg,
            "response": msg,
            "intent": primary,
            "response_type": fail_rtype,
            "actions": [],
            "sources": [],
            "tasksCreated": False,
            "tasks": [],
            "assistant": ASSISTANT_NAME,
            "metadata": {
                "used_tools": True,
                "routing": intent.get("routing"),
                "tool_call_log": intent.get("_tool_call_log") or [],
            },
        }
        return _finalize(out, user, message, history, conversation_id)

    # If tools fully answered, compose from them only (no invented numbers)
    if tool_results and any(r.get("ok") and r.get("user_message") for r in tool_results):
        ctx = build_context(
            user=user,
            message=message,
            history=history,
            intent=intent,
            tool_results=tool_results,
            profile=profile,
            task_snapshot=snap,
        )
        out = compose(
            intent=intent,
            context=ctx,
            tool_results=tool_results,
            profile=profile,
        )
        # Preserve legacy fields for existing UI
        for tr in tool_results:
            if tr.get("tasksCreated"):
                out["tasksCreated"] = True
                out.setdefault("tasks", []).extend(tr.get("tasks") or [])
                out["task"] = tr.get("task")
                out["count"] = len(out["tasks"])
            if tr.get("memoriesSaved") is not None:
                out.setdefault("memoriesSaved", []).extend(tr["memoriesSaved"] or [])
            if tr.get("offerQuickActions"):
                out["offerQuickActions"] = True
            if tr.get("webSearch"):
                out["webSearch"] = True
        out.setdefault("tasksCreated", False)
        out.setdefault("tasks", [])
        meta = out.setdefault("metadata", {})
        if isinstance(meta, dict):
            meta["routing"] = intent.get("routing")
            meta["tool_call_log"] = intent.get("_tool_call_log") or []
            meta["used_tools"] = True
        return _finalize(out, user, message, history, conversation_id)

    # Resolution ladder: a project question with no tool answer searches the index once.
    if (
        _looks_like_project_question(message) or _guest_internals_question(message, user)
    ) and "project_search" not in tool_names:
        project_hits = execute_tools(
            ["project_search"],
            user=user,
            message=message,
            intent=intent,
            draft_task=draft_task,
        )
        if project_hits and any(r.get("ok") and r.get("user_message") for r in project_hits):
            ctx = build_context(
                user=user,
                message=message,
                history=history,
                intent=intent,
                tool_results=project_hits,
                profile=profile,
                task_snapshot=snap,
            )
            out = compose(
                intent={**intent, "primary_intent": "project.lookup"},
                context=ctx,
                tool_results=project_hits,
                profile=profile,
            )
            out.setdefault("tasksCreated", False)
            out.setdefault("tasks", [])
            meta = out.setdefault("metadata", {})
            if isinstance(meta, dict):
                meta["routing"] = "project_ladder"
                meta["used_tools"] = True
            return _finalize(out, user, message, history, conversation_id)

    # Fall through to legacy Gemini chat for general/health with orchestrated context
    # (doubt.ask / learning.explain are handled by doubt_explain tool above)
    if primary in (
        "health.guidance",
        "chat.general",
        "recommendation",
        "system.help",
    ) or (
        primary.startswith("learning")
        and primary not in ("learning.explain",)
        and not tool_results
    ):
        # Inject length policy into legacy by post-processing
        legacy = legacy_chat(
            message,
            user=user,
            history=history,
            force_create_task=False,
            draft_task=None,
        )
        if not legacy.get("success"):
            return legacy
        ctx = build_context(
            user=user,
            message=message,
            history=history,
            intent=intent,
            profile=profile,
            task_snapshot=snap,
        )
        out = compose(
            intent=intent,
            context=ctx,
            draft_reply=legacy.get("reply") or "",
            profile=profile,
        )
        # Preserve error response_type from legacy_chat on LLM outage
        if legacy.get("response_type") == "error":
            return {
                **legacy,
                "response": legacy.get("reply") or "",
                "response_type": "error",
            }
        # Keep suggested task / quick actions from legacy when relevant
        if legacy.get("suggestedTask"):
            out["suggestedTask"] = legacy["suggestedTask"]
        if legacy.get("offerQuickActions"):
            out["offerQuickActions"] = legacy["offerQuickActions"]
        out["tasksCreated"] = False
        out["tasks"] = []
        return _finalize(out, user, message, history, conversation_id)

    # Default: legacy path for anything not yet specialized
    legacy = legacy_chat(
        message,
        user=user,
        history=history,
        force_create_task=force_create_task,
        draft_task=draft_task,
    )
    if legacy.get("success"):
        legacy.setdefault("response", legacy.get("reply"))
        legacy.setdefault("response_type", "text")
        if legacy.get("response_type") == "error":
            legacy["intent"] = "error"
        else:
            legacy.setdefault("intent", primary)
        legacy.setdefault("assistant", ASSISTANT_NAME)
    return _finalize(legacy, user, message, history, conversation_id)


def _looks_like_project_question(message: str) -> bool:
    try:
        from api.niva.services.project_index import looks_like_project_question

        return looks_like_project_question(message)
    except Exception:
        return False


def _guest_internals_question(message: str, user) -> bool:
    """A non-admin asking how Dayflow/Niva is built gets the admin-only warning."""
    try:
        from api.niva.services.project_index import is_internals_question
        from api.views import is_super_admin

        return is_internals_question(message) and not is_super_admin(user)
    except Exception:
        return False


def _consume_pending_agent_answer(message: str, *, user) -> dict[str, Any] | None:
    from datetime import timedelta
    from django.utils import timezone
    from api.models import NivaPendingAction
    from api.niva.services.agent import resume_agent_run

    pending = NivaPendingAction.objects.filter(user=user, kind="agent_resume").first()
    if not pending:
        return None
    if timezone.now() - pending.created_at > timedelta(minutes=30):
        pending.delete()
        return None
    if re.match(r"^\s*(cancel|never ?mind|stop|forget it)\b", message or "", re.I):
        pending.delete()
        return None
    return resume_agent_run(user, pending, message)


def _consume_pending_task_answer(
    message: str, *, user, history, profile: dict[str, str]
) -> dict[str, Any] | None:
    """Finish (or continue) a task draft that is waiting on project / deadline."""
    try:
        from api.niva.services.task_intake import _active_pending, handle_pending
        from api.niva.services.workflow import run_tool

        if not _active_pending(user):
            return None
        tr_box: list[dict[str, Any] | None] = [None]

        def _intake_handler(**_kw) -> dict[str, Any]:
            res = handle_pending(user=user, message=message)
            tr_box[0] = res
            return res or {"ok": False, "response_type": "clarification", "user_message": ""}

        wf_res = run_tool(
            "task_create",
            handler=_intake_handler,
            user=user,
            message=message,
            intent={"primary_intent": "task.create", "entities": {}},
            args={},
        )
        if tr_box[0] is None:
            return None
        tr = wf_res
    except Exception:
        return None
    if tr is None:
        return None
    intent = {
        "primary_intent": "task.create",
        "response_mode": "ACTION",
        "reply_language": "en",
        "_original_message": message,
        "mood": "neutral",
    }
    out = compose(intent=intent, context={}, tool_results=[tr], profile=profile)
    if tr.get("tasksCreated"):
        out["tasksCreated"] = True
        out["tasks"] = tr.get("tasks") or []
        out["task"] = tr.get("task")
        out["count"] = tr.get("count") or 0
    out["tasksCreated"] = bool(out.get("tasksCreated"))
    out.setdefault("tasks", [])
    meta = out.setdefault("metadata", {})
    if isinstance(meta, dict):
        meta["skip_open_loop"] = True
    return out


def _finalize(
    result: dict[str, Any],
    user,
    message: str,
    history: list | None,
    conversation_id: int | None,
) -> dict[str, Any]:
    if not result.get("success"):
        return result
    try:
        conv = get_or_create_conversation(user, conversation_id)
        maybe_update_summary(
            conv,
            message=message,
            reply=result.get("reply") or "",
            intent=str(result.get("intent") or ""),
            history=history,
            skip_open_loop=bool((result.get("metadata") or {}).get("skip_open_loop")),
        )
        result["conversation_id"] = conv.id
    except Exception:
        pass
    result.setdefault("tasksCreated", False)
    result.setdefault("tasks", result.get("tasks") or [])
    result.setdefault("assistant", "Niva")
    # Ensure any "I'll remind you" promise is backed by a NivaOpenLoop row.
    try:
        from api.niva.flags import user_flag

        if user_flag(user, "NIVA_PROACTIVE_V2"):
            from api.niva.services.proactive.composer import ensure_promise_recorded

            ensure_promise_recorded(user, str(result.get("reply") or ""), source_message=message)
    except Exception:
        pass
    # Learn lasting facts in the background (never blocks the reply).
    try:
        from api.niva.services.memory.extractor import schedule_extraction

        schedule_extraction(user, message, str(result.get("intent") or ""))
    except Exception:
        pass
    return result
