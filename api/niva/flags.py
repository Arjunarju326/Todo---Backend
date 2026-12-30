"""Feature flags for Niva 3.0 (Jarvis) rollout.

Each phase ships dark behind an environment flag and optional per-user
override in ``NivaCompanionSettings.flags``. A global ``NivaFlagOverride``
row (set with ``manage.py niva_flag``) beats the environment without a
restart; overrides are cached for a few seconds per process.
"""

from __future__ import annotations

import os
import time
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
    "NIVA_TELEGRAM",
    "NIVA_VOICE",
    "NIVA_AUDIO_REPLIES",
    "NIVA_REFLECTION",
    "NIVA_SAFE_MODE",
)

_OVERRIDE_TTL = 5.0
_override_cache: dict[str, Any] = {"at": 0.0, "values": {}}


def _overrides() -> dict[str, bool]:
    now = time.monotonic()
    if now - _override_cache["at"] < _OVERRIDE_TTL:
        return _override_cache["values"]
    values: dict[str, bool] = {}
    try:
        from api.models import NivaFlagOverride

        values = dict(NivaFlagOverride.objects.values_list("name", "enabled"))
    except Exception:
        values = {}
    _override_cache["values"] = values
    _override_cache["at"] = now
    return values


def clear_flag_cache() -> None:
    _override_cache["at"] = 0.0
    _override_cache["values"] = {}


def flag(name: str, default: str = "0") -> bool:
    """Read a boolean flag: DB override first, then the environment."""
    overrides = _overrides()
    if name in overrides:
        return bool(overrides[name])
    return os.getenv(name, default).strip().lower() in {"1", "true", "yes", "on"}


def safe_mode() -> bool:
    """Panic switch: read-only answers, no writes, no proactive pushes."""
    return flag("NIVA_SAFE_MODE")


def user_flag(user: Any, name: str, default: str = "0") -> bool:
    """Check per-user override in ``NivaCompanionSettings.flags``, else global flag."""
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
