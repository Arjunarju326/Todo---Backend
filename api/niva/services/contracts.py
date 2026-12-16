"""Interface contracts for Niva 3.0 tools and bounded agent runs."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class ToolResult:
    ok: bool
    user_message: str = ""
    data: dict[str, Any] | None = None
    sources: list[dict[str, Any]] = field(default_factory=list)
    confidence: float | None = None
    side_effects: list[dict[str, Any]] = field(default_factory=list)
    undo: dict[str, Any] | None = None
    verified: bool = False
    source_trust: str = "internal"  # internal | external
    needs_followup: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "user_message": self.user_message,
            "data": self.data or {},
            "sources": list(self.sources),
            "confidence": self.confidence,
            "side_effects": list(self.side_effects),
            "undo": self.undo,
            "verified": self.verified,
            "source_trust": self.source_trust,
            "needs_followup": self.needs_followup,
        }


@dataclass
class AgentStep:
    index: int
    thought_summary: str
    tool: str
    args: dict[str, Any]
    result_digest: str
    ok: bool
    cost_tokens: int = 0
    elapsed_ms: int = 0
    source_trust: str = "internal"
