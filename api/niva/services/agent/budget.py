"""Execution and token budgets for bounded agent runs."""

from __future__ import annotations

import os
import time
from dataclasses import dataclass


@dataclass
class AgentBudget:
    max_steps: int = 8
    max_tool_errors: int = 2
    max_wall_ms: int = 45_000
    max_tokens: int = 24_000
    max_external_calls: int = 6
    max_writes: int = 3

    @classmethod
    def from_env(cls) -> "AgentBudget":
        def _int(name: str, default: int) -> int:
            try:
                return max(1, int(os.getenv(name, str(default))))
            except ValueError:
                return default

        return cls(
            max_steps=_int("NIVA_AGENT_MAX_STEPS", 8),
            max_tool_errors=_int("NIVA_AGENT_MAX_ERRORS", 2),
            max_wall_ms=_int("NIVA_AGENT_MAX_WALL_MS", 45_000),
            max_tokens=_int("NIVA_AGENT_MAX_TOKENS", 24_000),
            max_external_calls=_int("NIVA_AGENT_MAX_EXTERNAL", 6),
            max_writes=_int("NIVA_AGENT_MAX_WRITES", 3),
        )

    def exceeded_reason(self, pad, start_mono: float) -> str | None:
        if len(pad.steps) >= self.max_steps:
            return "max_steps"
        if pad.tool_errors >= self.max_tool_errors:
            return "max_tool_errors"
        if (time.monotonic() - start_mono) * 1000 >= self.max_wall_ms:
            return "max_wall_ms"
        if pad.tokens_used >= self.max_tokens:
            return "max_tokens"
        if pad.external_calls >= self.max_external_calls:
            return "max_external_calls"
        return None


def daily_agent_token_cap() -> int:
    try:
        return max(1000, int(os.getenv("NIVA_DAILY_AGENT_TOKENS", "300000")))
    except ValueError:
        return 300_000


def user_within_daily_agent_cap(user) -> bool:
    if not user or not getattr(user, "is_authenticated", False):
        return False
    try:
        from api.niva.services.usage import get_usage_today

        usage = get_usage_today(user)
        return int(usage.get("approxTokens") or 0) < daily_agent_token_cap()
    except Exception:
        return True
