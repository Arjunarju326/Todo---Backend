"""Feature flags for Niva 3.0 (Jarvis) rollout.

Each phase ships dark behind an environment flag and optional per-user
override in ``NivaCompanionSettings.flags``.
"""

from __future__ import annotations

import os
from typing import Any

ALL_FLAGS: tuple[str, ...] = (
    "NIVA_PGVECTOR",
    "NIVA_QUEUE",
    "NIVA_ENTITY_GRAPH",
    "NIVA_AGENT_LOOP",
    "NIVA_DEEP_RESEARCH",
    "NIVA_ADVISOR",
    "NIVA_PROACTIVE_V2",
    "NIVA_CONNECTORS",
    "NIVA_CHANNELS",
    "NIVA_VOICE",
    "NIVA_REFLECTION",
)


def flag(name: str, default: str = "0") -> bool:
    """Read a boolean env flag."""
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def user_flag(user: Any, name: str, default: str = "0") -> bool:
    """Check per-user override in ``NivaCompanionSettings.flags``, else global env."""
    if user is not None and getattr(user, "is_authenticated", False):
        settings_obj = getattr(user, "niva_settings", None)
        if settings_obj is None:
            try:
                from api.models import NivaCompanionSettings

                settings_obj = NivaCompanionSettings.objects.filter(user=user).first()
            except Exception:
                settings_obj = None
        overrides = getattr(settings_obj, "flags", None) if settings_obj else None
        if isinstance(overrides, dict) and name in overrides:
            return bool(overrides[name])
    return flag(name, default=default)


def all_flags_for_user(user: Any = None) -> dict[str, bool]:
    """Return effective boolean flags for diagnostics/settings."""
    return {name: user_flag(user, name) for name in ALL_FLAGS}
