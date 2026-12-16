"""Autonomy levels and risk-class enforcement for Niva 3.0.

Levels:
  0 = Observe (read-only, no writes)
  1 = Suggest (propose writes; user confirms each) [default]
  2 = Act on low risk (allow write_low/undoable actions directly)
  3 = Act with checkpoints (multi-write after plan approval; external sends still confirm)
"""

from __future__ import annotations

from typing import Any

LEVEL_OBSERVE = 0
LEVEL_SUGGEST = 1
LEVEL_ACT_LOW = 2
LEVEL_ACT_CHECKPOINTS = 3

VALID_CATEGORIES = ("tasks", "finance", "calendar", "email", "memory", "general")
LOCKED_LEVEL_1_RISKS = frozenset({"external", "destructive"})
LOCKED_LEVEL_1_CATEGORIES = frozenset({"email", "finance_move", "permissions"})


def default_autonomy_settings() -> dict[str, int]:
    return {
        "tasks": LEVEL_SUGGEST,
        "finance": LEVEL_SUGGEST,
        "calendar": LEVEL_SUGGEST,
        "email": LEVEL_SUGGEST,
        "memory": LEVEL_SUGGEST,
        "general": LEVEL_SUGGEST,
    }


def category_for_resource(resource: str) -> str:
    res = (resource or "").lower()
    if res in ("tasks", "habits", "goals"):
        return "tasks"
    if res in ("finance",):
        return "finance"
    if res in ("calendar", "events"):
        return "calendar"
    if res in ("email", "gmail", "channels"):
        return "email"
    if res in ("memories", "learning"):
        return "memory"
    return "general"


def get_autonomy_map(user) -> dict[str, int]:
    base = default_autonomy_settings()
    if not user or not getattr(user, "is_authenticated", False):
        return {k: LEVEL_OBSERVE for k in base}
    try:
        from api.models import NivaCompanionSettings

        obj = NivaCompanionSettings.objects.filter(user=user).first()
        saved = (obj.autonomy_settings or {}) if obj else {}
        for k in base:
            if k in saved:
                try:
                    lvl = max(0, min(3, int(saved[k])))
                except (TypeError, ValueError):
                    lvl = LEVEL_SUGGEST
                if k == "email":
                    lvl = min(lvl, LEVEL_SUGGEST)
                base[k] = lvl
    except Exception:
        pass
    return base


def set_autonomy_map(user, updates: dict[str, Any]) -> dict[str, int]:
    from api.models import NivaCompanionSettings

    obj, _ = NivaCompanionSettings.objects.get_or_create(user=user)
    cur = get_autonomy_map(user)
    for k, v in (updates or {}).items():
        if k not in cur:
            continue
        try:
            lvl = max(0, min(3, int(v)))
        except (TypeError, ValueError):
            continue
        if k == "email":
            lvl = min(lvl, LEVEL_SUGGEST)
        cur[k] = lvl
    obj.autonomy_settings = cur
    obj.save(update_fields=["autonomy_settings", "updated_at"])
    return cur


def effective_level(user, resource: str, risk_class: str) -> int:
    if risk_class in LOCKED_LEVEL_1_RISKS:
        return LEVEL_SUGGEST
    cat = category_for_resource(resource)
    return get_autonomy_map(user).get(cat, LEVEL_SUGGEST)
