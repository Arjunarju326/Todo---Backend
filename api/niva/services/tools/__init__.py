from .task_tools import task_create, task_list, task_complete, task_update
from .habit_tools import habit_get_today
from .goal_tools import goal_get_active
from .memory_tools import memory_save, memory_search, memory_archive
from .research_tools import web_search, news_search
from .learning_tools import (
    learning_create_plan,
    learning_get_progress,
    learning_generate_practice,
    learning_record_session,
)
from .admin_tools import users_list, system_internals_reply
from .activity_tools import get_activity
from .finance_tools import (
    add_transaction,
    list_transactions,
    spending_summary,
    compare_periods,
    top_expenses,
    budget_status,
    finance_insights,
)
from .doubt_tools import doubt_explain, save_doubt_learning
from .coach_tools import finance_coach, get_insights
from .project_tools import project_search
from .audit_tools import audit_list, audit_undo
from api.niva.services.memory.graph import entity_lookup, entity_merge, entity_update
from api.niva.services.research.pipeline import run_research
from api.niva.services.research.watch import research_watch_create
from api.niva.services.advisor.options import advisor_options
from api.niva.services.connectors import (
    calendar_cancel,
    calendar_conflicts,
    calendar_create,
    calendar_find_free,
    calendar_list,
    calendar_move,
    gmail_create_draft,
    gmail_list_needs_reply,
    gmail_summarize_thread,
)


def _research_deep_tool(*, user, message: str = "", intent: dict | None = None, draft_task=None):
    del draft_task
    entities = (intent or {}).get("entities") or {}
    q = str(entities.get("query") or message or "").strip()
    return run_research(q, user=user, depth=str(entities.get("depth") or ""))


TOOL_HANDLERS = {
    "finance_coach": finance_coach,
    "get_insights": get_insights,
    "task_create": task_create,
    "task_list": task_list,
    "task_complete": task_complete,
    "task_update": task_update,
    "habit_get_today": habit_get_today,
    "goal_get_active": goal_get_active,
    "memory_save": memory_save,
    "memory_search": memory_search,
    "memory_archive": memory_archive,
    "web_search": web_search,
    "news_search": news_search,
    "learning_create_plan": learning_create_plan,
    "learning_get_progress": learning_get_progress,
    "learning_generate_practice": learning_generate_practice,
    "learning_record_session": learning_record_session,
    "users_list": users_list,
    "system_internals": system_internals_reply,
    "get_activity": get_activity,
    "add_transaction": add_transaction,
    "list_transactions": list_transactions,
    "spending_summary": spending_summary,
    "compare_periods": compare_periods,
    "top_expenses": top_expenses,
    "budget_status": budget_status,
    "finance_insights": finance_insights,
    "doubt_explain": doubt_explain,
    "save_doubt_learning": save_doubt_learning,
    "project_search": project_search,
    "entity_lookup": entity_lookup,
    "entity_update": entity_update,
    "entity_merge": entity_merge,
    "research_deep": _research_deep_tool,
    "research_watch_create": research_watch_create,
    "advisor_options": advisor_options,
    "calendar_list": calendar_list,
    "calendar_find_free": calendar_find_free,
    "calendar_conflicts": calendar_conflicts,
    "calendar_create": calendar_create,
    "calendar_move": calendar_move,
    "calendar_cancel": calendar_cancel,
    "gmail_list_needs_reply": gmail_list_needs_reply,
    "gmail_summarize_thread": gmail_summarize_thread,
    "gmail_create_draft": gmail_create_draft,
    "audit_list": audit_list,
    "audit_undo": audit_undo,
}
