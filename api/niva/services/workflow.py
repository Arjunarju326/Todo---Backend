"""Niva tool workflow.

Every tool call walks the same steps:

    validate name → validate arguments → check permissions
    → check confirmation → execute the Django service → verify the result

The model selects a tool. This module decides whether it may run.
"""

from __future__ import annotations

import logging
from typing import Any, Callable

from api.niva.permissions import (
    ALLOW,
    WORKFLOW_STEPS,
    check_tool_permission,
    policy_for,
    tool_risk,
)
from api.niva.services.tool_registry import TOOL_BY_NAME

logger = logging.getLogger("niva.workflow")

Handler = Callable[..., dict[str, Any]]

_WRITE_RISKS = ("write_low", "write_high", "external", "destructive")


def run_tool(
    name: str,
    *,
    handler: Handler | None,
    user,
    message: str,
    intent: dict[str, Any],
    args: dict[str, Any] | None = None,
    draft_task: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one tool through the permission workflow. Never raises for policy failures."""
    args = dict(args or {})
    trace: list[str] = ["validate_name"]

    if handler is None:
        return _stop(
            name,
            trace,
            ok=False,
            status="missing",
            user_message=f"I don't have the “{name}” tool available yet.",
            reason="unknown_tool",
        )

    cleaned, arg_error = validate_arguments(name, args)
    if arg_error:
        trace.append("validate_arguments")
        return _stop(
            name,
            trace,
            ok=False,
            status="invalid_args",
            user_message=arg_error,
            reason="invalid_arguments",
            args=cleaned,
        )
    trace.append("validate_arguments")

    if tool_risk(name) in ("write_low", "write_high", "destructive"):
        from api.niva.flags import safe_mode

        if safe_mode():
            trace.append("check_permissions")
            return _stop(
                name,
                trace,
                ok=False,
                status="denied",
                user_message="Niva is in safe mode right now, so I can answer questions but can't change anything.",
                reason="safe_mode",
                args=cleaned,
            )

    decision = check_tool_permission(
        user,
        name,
        message=message,
        intent=intent,
        args=cleaned,
    )
    trace.append("check_permissions")
    if not decision.allowed and decision.status != "confirm":
        logger.info("niva_permission deny tool=%s reason=%s user=%s", name, decision.reason, getattr(user, "id", None))
        return _stop(
            name,
            trace,
            ok=False,
            status="denied",
            user_message=decision.user_message,
            reason=decision.reason,
            permission=decision.as_dict(),
            args=cleaned,
        )

    trace.append("check_confirmation")
    if decision.needs_confirmation:
        logger.info("niva_permission confirm tool=%s user=%s", name, getattr(user, "id", None))
        return _stop(
            name,
            trace,
            ok=False,
            status="needs_confirmation",
            user_message=decision.user_message,
            reason=decision.reason,
            permission=decision.as_dict(),
            args=cleaned,
            response_type="permission_confirmation",
        )

    trace.append("execute")
    try:
        result = handler(
            user=user,
            message=message,
            intent=intent,
            draft_task=draft_task,
        )
    except Exception as exc:
        logger.warning("tool %s failed: %s", name, exc)
        trace.append("verify_result")
        return _stop(
            name,
            trace,
            ok=False,
            status="error",
            user_message=(
                "I couldn't complete that action because the service failed. "
                "I couldn't verify whether any changes were saved. "
                "Please check the affected records before retrying."
            ),
            reason=type(exc).__name__,
            permission=decision.as_dict(),
            args=cleaned,
            error=str(exc)[:200],
        )

    verified = verify_result(name, result)
    trace.append("verify_result")
    verified["tool"] = name
    verified["workflow"] = list(trace)
    verified["permission"] = decision.as_dict()
    verified["workflow_status"] = "ok" if verified.get("ok") else "failed"
    verified.setdefault("source_trust", "external" if decision.effect == "external" else "internal")
    if decision.status != ALLOW:
        verified["workflow_status"] = decision.status

    risk = tool_risk(name)
    if (
        verified.get("ok")
        and risk in _WRITE_RISKS
        and verified.get("response_type") != "clarification"
    ):
        try:
            from api.niva.services.audit.log import record_audit
            from api.niva.services.autonomy.levels import effective_level

            pol = policy_for(name) or {}
            lvl = effective_level(user, pol.get("resource") or "general", risk)
            audit_row = record_audit(
                user,
                tool=name,
                args=cleaned,
                result=verified,
                run=intent.get("_run_obj"),
                channel=str(intent.get("_channel") or "web"),
                autonomy_level=lvl,
            )
            if audit_row is not None:
                verified.setdefault("data", {})
                if isinstance(verified["data"], dict):
                    verified["data"]["audit_id"] = audit_row.id
        except Exception as exc:
            logger.debug("audit record failed tool=%s err=%s", name, exc)

    return verified


def validate_arguments(name: str, args: dict[str, Any]) -> tuple[dict[str, Any], str]:
    """Type-check provided args against the tool schema.

    Empty args are valid: the keyword router often lets the handler read the
    user message. A provided value with the wrong type or enum is refused.
    """
    spec = TOOL_BY_NAME.get(name) or {}
    schema = (spec.get("parameters") or {}) if isinstance(spec, dict) else {}
    properties = schema.get("properties") or {}
    cleaned: dict[str, Any] = {}

    for key, value in (args or {}).items():
        if value is None or value == "":
            continue
        prop = properties.get(key)
        if prop and not _value_matches(value, prop):
            expected = prop.get("type") or "value"
            enum = prop.get("enum")
            if enum:
                return cleaned, (
                    f"I can't use {key}={value!r} for {name}. "
                    f"It needs to be one of: {', '.join(str(x) for x in enum)}."
                )
            return cleaned, f"I can't use {key}={value!r} for {name}. It needs to be a {expected}."
        cleaned[key] = value

    required = list(schema.get("required") or [])
    if cleaned and required:
        missing = [key for key in required if key not in cleaned]
        if missing:
            return cleaned, f"I need {', '.join(missing)} before I can run {name}."

    return cleaned, ""


def verify_result(name: str, result: Any) -> dict[str, Any]:
    """A success claim is real only when the service returned ok=True."""
    if not isinstance(result, dict):
        return {
            "ok": False,
            "verified": False,
            "tool": name,
            "user_message": "The action did not return a verified result, so I won't treat it as done.",
        }
    out = dict(result)
    if out.get("ok") is not True or out.get("verified") is False:
        invalid_success = out.get("ok") is not False
        out["ok"] = False
        out["verified"] = False
        if invalid_success or not out.get("user_message"):
            out["user_message"] = "The action did not return a verified result, so I won't treat it as done."
        return out
    out["verified"] = bool(out.get("ok"))
    if out.get("ok") and not (out.get("user_message") or out.get("data") is not None):
        out["ok"] = False
        out["verified"] = False
        out["user_message"] = "The action finished without a result I can confirm, so I won't say it's done."
    return out


def _value_matches(value: Any, prop: dict[str, Any]) -> bool:
    expected = prop.get("type")
    enum = prop.get("enum")
    if enum is not None and value not in enum:
        # Allow case-insensitive enum matches; the executor normalizes later.
        if not (isinstance(value, str) and value.upper() in {str(item).upper() for item in enum}):
            return False
    if expected == "string":
        return isinstance(value, str)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return True


def _stop(
    name: str,
    trace: list[str],
    *,
    ok: bool,
    status: str,
    user_message: str,
    reason: str,
    args: dict[str, Any] | None = None,
    permission: dict[str, Any] | None = None,
    response_type: str = "error",
    error: str = "",
) -> dict[str, Any]:
    # Steps that did not run stay off the trace so logs show where it stopped.
    out: dict[str, Any] = {
        "tool": name,
        "ok": ok,
        "verified": False,
        "user_message": user_message,
        "response_type": response_type,
        "workflow": list(trace),
        "workflow_status": status,
        "workflow_reason": reason,
        "args": args or {},
    }
    if permission:
        out["permission"] = permission
    if error:
        out["error"] = error
    # Keep the full step list available without pretending later steps ran.
    out["workflow_defined"] = list(WORKFLOW_STEPS)
    return out
