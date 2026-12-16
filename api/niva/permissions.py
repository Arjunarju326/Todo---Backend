"""Server-side permissions for Niva tools.

Niva may read and change the signed-in user's own Dayflow records
(tasks, habits, goals, money, memories, activity, learning).
She may not touch another user's rows, run SQL, or use admin tools
unless the caller is the Dayflow superadmin.

Destructive actions need a clear request. Live web search stays
inside the daily search cap.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# How a tool is allowed to touch data.
READ = "read"
WRITE = "write"
DESTRUCTIVE = "destructive"
EXTERNAL = "external"
ADMIN = "admin"

# What the checker decided.
ALLOW = "allow"
DENY = "deny"
CONFIRM = "confirm"

# Fixed order the executor walks. Kept here so the API and tests share it.
WORKFLOW_STEPS = (
    "validate_name",
    "validate_arguments",
    "check_permissions",
    "check_confirmation",
    "execute",
    "verify_result",
)

# effect, and whether a vague call should be refused until the user is clear.
# confirm="explicit" means the routed intent (or the message) must match.
# confirm="ask" means stop and ask before the handler runs.
_POLICIES: dict[str, dict[str, Any]] = {
    "task_list": {"effect": READ, "resource": "tasks"},
    "task_create": {"effect": WRITE, "resource": "tasks", "intent": "task.create"},
    "task_update": {"effect": WRITE, "resource": "tasks", "intent": "task.update", "needs_target": True},
    "task_complete": {"effect": WRITE, "resource": "tasks", "intent": "task.complete", "needs_target": True},
    "habit_get_today": {"effect": READ, "resource": "habits"},
    "goal_get_active": {"effect": READ, "resource": "goals"},
    "memory_search": {"effect": READ, "resource": "memories"},
    "memory_save": {"effect": WRITE, "resource": "memories", "intent": "memory.save"},
    "memory_archive": {
        "effect": DESTRUCTIVE,
        "resource": "memories",
        "intent": "memory.forget",
        "confirm": "explicit",
    },
    "web_search": {"effect": EXTERNAL, "resource": "web"},
    "news_search": {"effect": EXTERNAL, "resource": "web"},
    "learning_create_plan": {"effect": WRITE, "resource": "learning", "intent": "learning.plan"},
    "learning_get_progress": {"effect": READ, "resource": "learning"},
    "learning_generate_practice": {"effect": WRITE, "resource": "learning", "intent": "learning.practice"},
    "learning_record_session": {"effect": WRITE, "resource": "learning", "intent": "learning.session"},
    "get_activity": {"effect": READ, "resource": "activity"},
    "add_transaction": {"effect": WRITE, "resource": "finance", "intent": "finance.add"},
    "list_transactions": {"effect": READ, "resource": "finance"},
    "spending_summary": {"effect": READ, "resource": "finance"},
    "compare_periods": {"effect": READ, "resource": "finance"},
    "top_expenses": {"effect": READ, "resource": "finance"},
    "budget_status": {"effect": READ, "resource": "finance"},
    "finance_insights": {"effect": READ, "resource": "finance"},
    "finance_coach": {"effect": READ, "resource": "finance"},
    "get_insights": {"effect": READ, "resource": "insights"},
    "doubt_explain": {"effect": READ, "resource": "doubt", "risk": "read"},
    "project_search": {"effect": READ, "resource": "project", "risk": "read"},
    "save_doubt_learning": {
        "effect": WRITE,
        "resource": "learning",
        "intent": "doubt.save",
        "confirm": "explicit",
        "risk": "write_low",
    },
    "system_internals": {"effect": READ, "resource": "system", "risk": "read"},
    "users_list": {"effect": ADMIN, "resource": "users", "admin_only": True, "risk": "read"},
    # Niva 3.0 (Jarvis) tools
    "entity_lookup": {"effect": READ, "resource": "memories", "risk": "read"},
    "entity_update": {"effect": WRITE, "resource": "memories", "confirm": "ask", "risk": "write_low"},
    "entity_merge": {"effect": WRITE, "resource": "memories", "confirm": "explicit", "risk": "write_high"},
    "research_deep": {"effect": EXTERNAL, "resource": "web", "risk": "external"},
    "research_watch_create": {"effect": WRITE, "resource": "learning", "confirm": "ask", "risk": "write_low"},
    "advisor_options": {"effect": READ, "resource": "advisor", "risk": "read"},
    "calendar_list": {"effect": READ, "resource": "calendar", "risk": "read"},
    "calendar_find_free": {"effect": READ, "resource": "calendar", "risk": "read"},
    "calendar_conflicts": {"effect": READ, "resource": "calendar", "risk": "read"},
    "calendar_create": {"effect": WRITE, "resource": "calendar", "confirm": "ask", "risk": "write_low"},
    "calendar_move": {"effect": WRITE, "resource": "calendar", "confirm": "ask", "risk": "write_high"},
    "calendar_cancel": {"effect": DESTRUCTIVE, "resource": "calendar", "confirm": "ask", "risk": "destructive"},
    "gmail_list_needs_reply": {"effect": READ, "resource": "email", "risk": "sensitive_read"},
    "gmail_summarize_thread": {"effect": READ, "resource": "email", "risk": "sensitive_read"},
    "gmail_create_draft": {"effect": WRITE, "resource": "email", "intent": "email.draft", "confirm": "explicit", "risk": "write_low"},
    "audit_list": {"effect": READ, "resource": "system", "risk": "read"},
    "audit_undo": {"effect": WRITE, "resource": "system", "intent": "audit.undo", "confirm": "explicit", "risk": "write_high"},
}


def tool_risk(name: str) -> str:
    """Return canonical risk class: read | sensitive_read | write_low | write_high | external | destructive."""
    pol = policy_for(name) or {}
    if pol.get("risk"):
        return str(pol["risk"])
    eff = pol.get("effect") or READ
    if eff == DESTRUCTIVE:
        return "destructive"
    if eff == WRITE:
        return "write_low"
    if eff == EXTERNAL:
        return "external"
    return "read"

_FORGET_RE_SRC = r"\b(forget|delete|remove|erase|archive)\b"
_YES_RE_SRC = r"^\s*(yes|yeah|yep|yup|ok|okay|confirm|do it|go ahead|sure)\b"


@dataclass
class PermissionDecision:
    status: str
    allowed: bool
    effect: str = ""
    resource: str = ""
    reason: str = ""
    user_message: str = ""
    needs_confirmation: bool = False
    scope: str = "own"

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "allowed": self.allowed,
            "effect": self.effect,
            "resource": self.resource,
            "reason": self.reason,
            "scope": self.scope,
            "needsConfirmation": self.needs_confirmation,
        }


def policy_for(tool_name: str) -> dict[str, Any] | None:
    spec = _POLICIES.get(tool_name)
    return dict(spec) if spec else None


def _authenticated(user) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    return bool(getattr(user, "id", None))


def _is_admin(user) -> bool:
    try:
        from api.views import is_super_admin

        return bool(is_super_admin(user))
    except Exception:
        return False


def _search_allowed(user) -> bool:
    try:
        from api.niva.services.doubt import search_allowed

        return bool(search_allowed(user))
    except Exception:
        return True


def _message_matches(message: str, pattern: str) -> bool:
    import re

    return bool(re.search(pattern, message or "", re.I))


def check_tool_permission(
    user,
    tool_name: str,
    *,
    message: str = "",
    intent: dict[str, Any] | None = None,
    args: dict[str, Any] | None = None,
) -> PermissionDecision:
    """Decide whether this user may run this tool right now.

    Own-data reads and writes are allowed for any signed-in user.
    The handlers still filter every query by that user. ``args`` is accepted
    so the workflow can pass tool arguments through; target matching stays
    in the handler.
    """
    intent = intent or {}
    _ = args
    name = (tool_name or "").strip()

    if not _authenticated(user):
        return PermissionDecision(
            status=DENY,
            allowed=False,
            reason="unauthenticated",
            user_message="Sign in so I can use your Dayflow data. I won't touch anything until you do.",
            scope="none",
        )

    # The model must never be handed a SQL or raw-query tool.
    lowered = name.lower()
    if any(tok in lowered for tok in ("sql", "raw_query", "rawquery", "shell", "exec")):
        return PermissionDecision(
            status=DENY,
            allowed=False,
            reason="forbidden_tool",
            user_message="I can't run raw database or system commands. Ask me in normal language and I'll use your Dayflow tools.",
            scope="none",
        )

    policy = policy_for(name)
    if not policy:
        return PermissionDecision(
            status=DENY,
            allowed=False,
            reason="unknown_tool",
            user_message=f"I don't have permission to run “{name}”.",
            scope="none",
        )

    effect = policy["effect"]
    resource = policy["resource"]
    scope = "admin" if policy.get("admin_only") else "own"

    if policy.get("admin_only") and not _is_admin(user):
        return PermissionDecision(
            status=DENY,
            allowed=False,
            effect=effect,
            resource=resource,
            reason="admin_only",
            scope=scope,
            user_message=(
                "I can only share the Dayflow user list with the superadmin. "
                "Ask me about your own tasks, money, or plans."
            ),
        )

    if effect == EXTERNAL and not _search_allowed(user):
        return PermissionDecision(
            status=DENY,
            allowed=False,
            effect=effect,
            resource=resource,
            reason="search_cap",
            scope=scope,
            user_message=(
                "I've hit today's web search limit, so I can't look that up right now. "
                "I can still answer from your Dayflow data."
            ),
        )

    primary = str(intent.get("primary_intent") or "")
    expected = str(policy.get("intent") or "")
    confirmed = bool(intent.get("confirmed") or intent.get("permission_confirmed"))
    confirm_mode = policy.get("confirm") or ""
    risk_class = policy.get("risk") or (
        "destructive" if effect == DESTRUCTIVE else "write_low" if effect == WRITE else "read"
    )

    # Injection guard: if untrusted external text is in context, writes require explicit confirmation.
    if intent.get("_saw_untrusted") and effect in (WRITE, DESTRUCTIVE) and not confirmed:
        return PermissionDecision(
            status=CONFIRM,
            allowed=False,
            effect=effect,
            resource=resource,
            reason="untrusted_context_confirm",
            scope=scope,
            needs_confirmation=True,
            user_message=f"Because external content is in context, please confirm before I run {name}.",
        )

    # Autonomy level enforcement inside multi-step agent loop
    if intent.get("_in_agent_loop") and effect in (WRITE, DESTRUCTIVE):
        from api.niva.services.autonomy.levels import LEVEL_ACT_LOW, LEVEL_OBSERVE, effective_level

        lvl = effective_level(user, resource, risk_class)
        if lvl <= LEVEL_OBSERVE:
            return PermissionDecision(
                status=DENY,
                allowed=False,
                effect=effect,
                resource=resource,
                reason="autonomy_observe_only",
                scope=scope,
                user_message=f"Autonomy for {resource} is set to Observe-only, so I didn't run {name}.",
            )
        if lvl < LEVEL_ACT_LOW and not confirmed:
            return PermissionDecision(
                status=CONFIRM,
                allowed=False,
                effect=effect,
                resource=resource,
                reason="needs_confirmation",
                scope=scope,
                needs_confirmation=True,
                user_message=_confirm_message(name, resource),
            )

    if confirm_mode == "ask" and not confirmed:
        return PermissionDecision(
            status=CONFIRM,
            allowed=False,
            effect=effect,
            resource=resource,
            reason="needs_confirmation",
            scope=scope,
            needs_confirmation=True,
            user_message=_confirm_message(name, resource),
        )

    if confirm_mode == "explicit" and expected and primary != expected and not confirmed:
        # A destructive or save-on-confirm tool called off-intent.
        if name == "memory_archive" and _message_matches(message, _FORGET_RE_SRC):
            pass
        elif name == "save_doubt_learning" and _message_matches(message, _YES_RE_SRC):
            pass
        else:
            return PermissionDecision(
                status=DENY,
                allowed=False,
                effect=effect,
                resource=resource,
                reason="not_explicit",
                scope=scope,
                user_message=_explicit_message(name),
            )

    return PermissionDecision(
        status=ALLOW,
        allowed=True,
        effect=effect,
        resource=resource,
        reason="own_data" if scope == "own" else "admin",
        scope=scope,
    )


def _confirm_message(tool_name: str, resource: str) -> str:
    if resource == "memories":
        return "That would remove a saved memory. Say yes if you want me to forget it."
    if resource == "tasks":
        return "That would delete a task. Say yes if you want me to remove it."
    return f"I need a yes before I run {tool_name}."


def _explicit_message(tool_name: str) -> str:
    if tool_name == "memory_archive":
        return "Tell me which memory to forget, and I'll remove only that one."
    if tool_name == "save_doubt_learning":
        return "Say yes if you want me to save that explanation to your learning notes."
    return "I need a clearer request before I change that."


def permissions_catalog(user) -> list[dict[str, Any]]:
    """What this user may do, for settings / debugging. No secrets."""
    admin = _is_admin(user) if _authenticated(user) else False
    signed_in = _authenticated(user)
    rows = []
    for name, policy in _POLICIES.items():
        if policy.get("admin_only") and not admin:
            granted = False
            reason = "admin_only"
        elif not signed_in:
            granted = False
            reason = "unauthenticated"
        else:
            granted = True
            reason = "admin" if policy.get("admin_only") else "own_data"
        rows.append(
            {
                "tool": name,
                "effect": policy["effect"],
                "resource": policy["resource"],
                "scope": "admin" if policy.get("admin_only") else "own",
                "granted": granted,
                "reason": reason,
                "confirm": policy.get("confirm") or "",
            }
        )
    return rows


def workflow_description() -> list[dict[str, str]]:
    labels = {
        "validate_name": "Check the tool is one Niva is allowed to call.",
        "validate_arguments": "Check the arguments match the tool schema.",
        "check_permissions": "Allow only this user's own Dayflow data, or admin tools for the superadmin.",
        "check_confirmation": "Stop and ask before a destructive change that is not explicit.",
        "execute": "Run the Django service. The model never writes SQL.",
        "verify_result": "Treat the action as done only when the service returns a verified result.",
    }
    return [{"step": step, "does": labels[step]} for step in WORKFLOW_STEPS]
