"""Niva tool registry — name, description, JSON schema for Gemini function calling."""

from __future__ import annotations

from typing import Any

# Each entry: handler key in TOOL_HANDLERS + Gemini-facing schema.
# Args are merged into intent["entities"] before the handler runs.

TOOL_SPECS: list[dict[str, Any]] = [
    {
        "name": "task_create",
        "description": "Create one or more tasks in Dayflow from the user message. Use when the user wants to add/remind a task.",
        "parameters": {
            "type": "object",
            "properties": {
                "title_hint": {
                    "type": "string",
                    "description": "Optional short task title if clearly stated",
                },
            },
        },
        "intent": "task.create",
    },
    {
        "name": "task_list",
        "description": "List the user's open tasks / due today / overdue from the database.",
        "parameters": {"type": "object", "properties": {}},
        "intent": "task.list",
    },
    {
        "name": "task_complete",
        "description": "Mark a matching open task as done.",
        "parameters": {
            "type": "object",
            "properties": {
                "title_hint": {
                    "type": "string",
                    "description": "Title fragment of the task to complete",
                },
            },
        },
        "intent": "task.complete",
    },
    {
        "name": "habit_get_today",
        "description": "Show habit streaks / today's habit status.",
        "parameters": {"type": "object", "properties": {}},
        "intent": "habit.query",
    },
    {
        "name": "goal_get_active",
        "description": "Show active learning goals and progress.",
        "parameters": {"type": "object", "properties": {}},
        "intent": "goal.progress",
    },
    {
        "name": "memory_save",
        "description": "Save a fact or preference the user asked to remember.",
        "parameters": {"type": "object", "properties": {}},
        "intent": "memory.save",
    },
    {
        "name": "memory_search",
        "description": "Recall saved memories about the user.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to look up in memory"},
            },
        },
        "intent": "memory.recall",
    },
    {
        "name": "memory_archive",
        "description": "Forget / archive a memory the user wants removed.",
        "parameters": {"type": "object", "properties": {}},
        "intent": "memory.forget",
    },
    {
        "name": "web_search",
        "description": "Search the live web (Tavily) for current external facts. Not for personal Dayflow data.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "English search query"},
            },
            "required": ["query"],
        },
        "intent": "research.web",
    },
    {
        "name": "news_search",
        "description": "Search recent news headlines via Tavily.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "News topic query"},
            },
        },
        "intent": "research.news",
    },
    {
        "name": "learning_create_plan",
        "description": "Create or refresh a learning roadmap for a skill/topic.",
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {"type": "string", "description": "Skill or topic to learn"},
            },
        },
        "intent": "learning.plan",
    },
    {
        "name": "learning_get_progress",
        "description": "Show learning skill progress.",
        "parameters": {"type": "object", "properties": {}},
        "intent": "learning.progress",
    },
    {
        "name": "learning_generate_practice",
        "description": "Generate a practice question / quiz on a topic.",
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {"type": "string"},
            },
        },
        "intent": "learning.practice",
    },
    {
        "name": "get_activity",
        "description": "What the user did in Dayflow for a period (tasks, transactions, habits, notes). Use for 'what did I do' / activity recall.",
        "parameters": {
            "type": "object",
            "properties": {
                "period": {
                    "type": "string",
                    "description": "today | yesterday | this_week | last_week | this_month",
                },
                "kind": {
                    "type": "string",
                    "description": "Optional filter: task | transaction | habit | note | goal",
                },
            },
        },
        "intent": "activity.recall",
    },
    {
        "name": "add_transaction",
        "description": "Log an expense or income into Dayflow finance. Only after amount is clear. Confirm only after DB write.",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "amount": {"type": "number"},
                "type": {
                    "type": "string",
                    "enum": ["EXPENSE", "INCOME", "DEBT_PAYMENT", "TRANSFER"],
                },
                "category": {"type": "string"},
            },
            "required": ["amount"],
        },
        "intent": "finance.add",
    },
    {
        "name": "list_transactions",
        "description": "List recent transactions with optional period/category filters.",
        "parameters": {
            "type": "object",
            "properties": {
                "period": {"type": "string"},
                "category": {"type": "string"},
                "tx_type": {"type": "string"},
            },
        },
        "intent": "finance.list",
    },
    {
        "name": "spending_summary",
        "description": "Exact spending totals from the database for a period, optionally by category. Never invent numbers.",
        "parameters": {
            "type": "object",
            "properties": {
                "period": {
                    "type": "string",
                    "description": "today | yesterday | this_week | last_week | this_month | last_month",
                },
                "category": {"type": "string", "description": "e.g. FOOD, TRANSPORT"},
                "group_by": {"type": "string", "enum": ["category", "type"]},
            },
        },
        "intent": "finance.summary",
    },
    {
        "name": "compare_periods",
        "description": "Compare spending between two periods using DB aggregates.",
        "parameters": {
            "type": "object",
            "properties": {
                "period_a": {"type": "string"},
                "period_b": {"type": "string"},
            },
        },
        "intent": "finance.compare",
    },
    {
        "name": "top_expenses",
        "description": "Largest expenses in a period.",
        "parameters": {
            "type": "object",
            "properties": {"period": {"type": "string"}},
        },
        "intent": "finance.top",
    },
    {
        "name": "budget_status",
        "description": "Budget / income vs expense status for this month (no per-category limits yet).",
        "parameters": {
            "type": "object",
            "properties": {"category": {"type": "string"}},
        },
        "intent": "finance.budget",
    },
    {
        "name": "finance_insights",
        "description": "Rule-based spending insights (spikes, large one-offs, recurring).",
        "parameters": {"type": "object", "properties": {}},
        "intent": "finance.insights",
    },
    {
        "name": "finance_coach",
        "description": (
            "Personal finance coaching from the user's OWN numbers: where money goes, how much to "
            "save, emergency fund, and where to invest (options with risk, live rates). Use for "
            "'how should I manage/save/invest my money', 'where to invest', 'financial advice'."
        ),
        "parameters": {"type": "object", "properties": {}},
        "intent": "finance.coach",
    },
    {
        "name": "get_insights",
        "description": (
            "Behaviour patterns Niva learned from the user's tasks and spending (e.g. misses Friday "
            "deadlines, rising food spend) plus predictions. Use for 'what are my habits/patterns', "
            "'how do I usually...', 'predict my week'."
        ),
        "parameters": {"type": "object", "properties": {}},
        "intent": "insights.recall",
    },
    {
        "name": "users_list",
        "description": "List Dayflow users (superadmin only).",
        "parameters": {"type": "object", "properties": {}},
        "intent": "admin.users",
        "admin_only": True,
    },
    {
        "name": "system_internals",
        "description": "Explain how Niva is built / architecture (high level).",
        "parameters": {"type": "object", "properties": {}},
        "intent": "system.internals",
    },
    {
        "name": "doubt_explain",
        "description": (
            "Answer a conceptual doubt (what/why/how). Searches the web only when "
            "fresh/external info is needed. Cites sources and offers to save learning — never auto-saves."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "English form of the user's doubt",
                },
                "force_search": {
                    "type": "boolean",
                    "description": "True if user asked to search online or needs latest info",
                },
            },
            "required": ["query"],
        },
        "intent": "doubt.ask",
    },
    {
        "name": "project_search",
        "description": (
            "Search Dayflow itself: screens, sidebar paths, models, and table names. "
            "Use for 'where do I', 'which table', 'what can you do in Dayflow', and how a screen works. "
            "Do not use for the user's personal totals or for news."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "What to look up in the Dayflow project index",
                },
            },
            "required": ["query"],
        },
        "intent": "project.lookup",
    },
    {
        "name": "save_doubt_learning",
        "description": (
            "Save the last doubt explanation to learning notes. Only when the user "
            "explicitly confirms (yes / save this). Never auto-save web results."
        ),
        "parameters": {"type": "object", "properties": {}},
        "intent": "doubt.save",
    },
    {
        "name": "entity_lookup",
        "description": "Look up saved people, places, organizations, or projects in the user's entity graph.",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}}},
        "intent": "entity.lookup",
        "risk": "read",
        "idempotent": True,
        "undoable": False,
    },
    {
        "name": "entity_update",
        "description": "Update attributes or aliases of a saved person, place, or project entity.",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}, "kind": {"type": "string"}}},
        "intent": "entity.update",
        "risk": "write_low",
    },
    {
        "name": "entity_merge",
        "description": "Merge two duplicate entity graph nodes (requires explicit confirmation).",
        "parameters": {"type": "object", "properties": {"source_id": {"type": "integer"}, "target_id": {"type": "integer"}}},
        "intent": "entity.merge",
        "risk": "write_high",
    },
    {
        "name": "research_deep",
        "description": "Run multi-source deep research with verified quotes, confidence scores, and citations.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "depth": {"type": "string", "enum": ["quick", "standard", "deep"]},
            },
            "required": ["query"],
        },
        "intent": "research.deep",
        "risk": "external",
    },
    {
        "name": "research_watch_create",
        "description": "Watch a topic on a daily or weekly schedule and notify when verified facts change.",
        "parameters": {
            "type": "object",
            "properties": {
                "topic": {"type": "string"},
                "frequency": {"type": "string", "enum": ["daily", "weekly"]},
            },
            "required": ["topic"],
        },
        "intent": "research.watch",
        "risk": "write_low",
    },
    {
        "name": "advisor_options",
        "description": "Build a structured decision frame with 3-6 scored options, trade-offs, and sensitivity analysis.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]},
        "intent": "advice.options",
        "risk": "read",
    },
    {
        "name": "calendar_list",
        "description": "List synced calendar events and Dayflow events in a window.",
        "parameters": {"type": "object", "properties": {"range": {"type": "string"}}},
        "intent": "calendar.list",
        "risk": "read",
    },
    {
        "name": "calendar_find_free",
        "description": "Find free time slots in the user's calendar.",
        "parameters": {"type": "object", "properties": {"duration": {"type": "integer"}, "window": {"type": "string"}}},
        "intent": "calendar.free",
        "risk": "read",
    },
    {
        "name": "calendar_conflicts",
        "description": "Detect overlapping calendar events.",
        "parameters": {"type": "object", "properties": {"range": {"type": "string"}}},
        "intent": "calendar.conflicts",
        "risk": "read",
    },
    {
        "name": "calendar_create",
        "description": "Schedule a new calendar event block.",
        "parameters": {"type": "object", "properties": {"title": {"type": "string"}, "start_at": {"type": "string"}, "duration": {"type": "integer"}}},
        "intent": "calendar.create",
        "risk": "write_low",
        "undoable": True,
    },
    {
        "name": "calendar_move",
        "description": "Move an existing calendar event to a new time.",
        "parameters": {"type": "object", "properties": {"event_id": {"type": "integer"}, "start_at": {"type": "string"}}},
        "intent": "calendar.move",
        "risk": "write_high",
    },
    {
        "name": "calendar_cancel",
        "description": "Cancel a calendar event.",
        "parameters": {"type": "object", "properties": {"event_id": {"type": "integer"}}},
        "intent": "calendar.cancel",
        "risk": "destructive",
    },
    {
        "name": "gmail_list_needs_reply",
        "description": "List recent emails flagged as needing a reply (metadata/snippets only).",
        "parameters": {"type": "object", "properties": {}},
        "intent": "email.list",
        "risk": "sensitive_read",
    },
    {
        "name": "gmail_summarize_thread",
        "description": "Summarize synced email thread snippets.",
        "parameters": {"type": "object", "properties": {"thread_id": {"type": "string"}}},
        "intent": "email.summary",
        "risk": "sensitive_read",
    },
    {
        "name": "gmail_create_draft",
        "description": "Prepare a Gmail draft without sending (user must confirm before sending).",
        "parameters": {"type": "object", "properties": {"to": {"type": "string"}, "subject": {"type": "string"}, "body": {"type": "string"}}},
        "intent": "email.draft",
        "risk": "write_high",
    },
    {
        "name": "audit_list",
        "description": "Show actions Niva has taken on the user's behalf.",
        "parameters": {"type": "object", "properties": {}},
        "intent": "audit.list",
        "risk": "read",
    },
    {
        "name": "audit_undo",
        "description": "Undo the most recent reversible Niva action.",
        "parameters": {"type": "object", "properties": {"audit_id": {"type": "integer"}}},
        "intent": "audit.undo",
        "risk": "write_high",
    },
]

TOOL_BY_NAME: dict[str, dict[str, Any]] = {s["name"]: s for s in TOOL_SPECS}

# Intents that skip Gemini FC (cheap + deterministic).
FAST_PATH_INTENTS = frozenset(
    {
        "profile.identity",
        "day.plan",
        "day.review",
        "companion.weekly",
        "companion.morning",
        "task.create",
        "task.complete",
        "finance.add",
        "finance.coach",
        "insights.recall",
        "memory.save",
        "memory.forget",
        "doubt.save",
        "admin.users",
        "system.internals",
        "project.lookup",
        "system.help",
    }
)

MAX_TOOL_STEPS = 4


def specs_for_user(user) -> list[dict[str, Any]]:
    from api.views import is_super_admin

    admin = False
    try:
        admin = bool(user and is_super_admin(user))
    except Exception:
        admin = False
    out = []
    for s in TOOL_SPECS:
        if s.get("admin_only") and not admin:
            continue
        out.append(s)
    return out


def gemini_tools_for_user(user):
    """Build ``google-genai`` Tool list for the user (respecting admin permissions)."""
    from google.genai import types

    decls = []
    for s in specs_for_user(user):
        schema = s.get("parameters") or {"type": "object", "properties": {}}
        decls.append(
            types.FunctionDeclaration(
                name=s["name"],
                description=s["description"],
                parameters_json_schema=schema,
            )
        )
    return [types.Tool(function_declarations=decls)] if decls else []


def intent_for_tool(name: str) -> str:
    spec = TOOL_BY_NAME.get(name) or {}
    return str(spec.get("intent") or "chat.general")
