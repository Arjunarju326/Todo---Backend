"""Per-run working scratchpad with untrusted sanitization and stall detection."""

from __future__ import annotations

import json
import re
from typing import Any

from api.niva.services.contracts import AgentStep

_INJECTION_LINE = re.compile(
    r"(?im)^\s*(?:ignore (?:all )?previous|system\s*:|assistant\s*:|developer\s*:|"
    r"<\s*/?(?:system|tool_call|function_call)\b|\{\"tool\"\s*:)"
)


def sanitize_untrusted(text: str, *, max_len: int = 1200) -> str:
    """Neutralize instruction-like lines in external content (defense in depth)."""
    cleaned_lines: list[str] = []
    for line in (text or "").splitlines():
        if _INJECTION_LINE.search(line):
            cleaned_lines.append("[redacted-instruction-like-text]")
        else:
            cleaned_lines.append(line)
    out = "\n".join(cleaned_lines).strip()
    if len(out) > max_len:
        out = out[: max_len - 1] + "…"
    return out


class Scratchpad:
    """Working memory for one bounded agent run (never persisted as long-term memory)."""

    def __init__(self, goal: str):
        self.goal = (goal or "").strip()
        self.steps: list[AgentStep] = []
        self.raw_results: list[dict[str, Any]] = []
        self.tokens_used: int = 0
        self.tool_errors: int = 0
        self.external_calls: int = 0
        self.writes_taken: int = 0
        self.saw_untrusted: bool = False
        self.notes: list[str] = []

    def add(
        self,
        index: int,
        *,
        thought_summary: str,
        tool: str,
        args: dict[str, Any],
        result: dict[str, Any],
        elapsed_ms: int = 0,
        cost_tokens: int = 0,
        is_external: bool = False,
        is_write: bool = False,
    ) -> AgentStep:
        ok = result.get("ok") is True and result.get("verified") is not False
        trust = str(result.get("source_trust") or ("external" if is_external else "internal"))
        if trust == "external":
            self.saw_untrusted = True
        msg = str(result.get("user_message") or "")
        if trust == "external":
            msg = sanitize_untrusted(msg, max_len=360)
        digest = msg[:360] or json.dumps(result.get("data") or {}, default=str)[:360]
        if not ok:
            self.tool_errors += 1
        if is_external:
            self.external_calls += 1
        if is_write and ok:
            self.writes_taken += 1
        self.tokens_used += max(0, int(cost_tokens or 0))
        step = AgentStep(
            index=index,
            thought_summary=(thought_summary or "")[:200],
            tool=tool,
            args=dict(args or {}),
            result_digest=digest,
            ok=ok,
            cost_tokens=cost_tokens,
            elapsed_ms=elapsed_ms,
            source_trust=trust,
        )
        self.steps.append(step)
        self.raw_results.append(dict(result))
        return step

    def repeated_failure(self, tool: str) -> bool:
        """True if the same tool failed twice in a row."""
        if len(self.steps) < 2:
            return False
        a, b = self.steps[-2], self.steps[-1]
        return a.tool == tool and b.tool == tool and (not a.ok) and (not b.ok)

    def stalled(self, tool: str, args: dict[str, Any]) -> bool:
        """True if the exact same tool+args were just executed on the previous step."""
        if not self.steps:
            return False
        last = self.steps[-1]
        return last.tool == tool and last.args == (args or {})

    def prompt_view(self) -> tuple[str, str]:
        """Return ``(trusted_scratchpad, untrusted_block)`` for the planner prompt."""
        trusted_lines: list[str] = []
        untrusted_lines: list[str] = []
        for s in self.steps:
            line = f"{s.index + 1}. {s.tool}({json.dumps(s.args, default=str)}) -> ok={s.ok}: {s.result_digest}"
            if s.source_trust == "external":
                untrusted_lines.append(sanitize_untrusted(line, max_len=400))
            else:
                trusted_lines.append(line)
        if self.notes:
            trusted_lines.append("Notes: " + " | ".join(self.notes[-4:]))
        return "\n".join(trusted_lines) or "(none yet)", "\n".join(untrusted_lines)

    def to_state(self) -> dict[str, Any]:
        return {
            "goal": self.goal,
            "tokens_used": self.tokens_used,
            "tool_errors": self.tool_errors,
            "external_calls": self.external_calls,
            "writes_taken": self.writes_taken,
            "saw_untrusted": self.saw_untrusted,
            "notes": list(self.notes),
            "steps": [
                {
                    "index": s.index,
                    "thought_summary": s.thought_summary,
                    "tool": s.tool,
                    "args": s.args,
                    "result_digest": s.result_digest,
                    "ok": s.ok,
                    "cost_tokens": s.cost_tokens,
                    "elapsed_ms": s.elapsed_ms,
                    "source_trust": s.source_trust,
                }
                for s in self.steps
            ],
        }

    @classmethod
    def from_state(cls, state: dict[str, Any]) -> "Scratchpad":
        pad = cls(goal=str(state.get("goal") or ""))
        pad.tokens_used = int(state.get("tokens_used") or 0)
        pad.tool_errors = int(state.get("tool_errors") or 0)
        pad.external_calls = int(state.get("external_calls") or 0)
        pad.writes_taken = int(state.get("writes_taken") or 0)
        pad.saw_untrusted = bool(state.get("saw_untrusted"))
        pad.notes = list(state.get("notes") or [])
        for raw in state.get("steps") or []:
            pad.steps.append(
                AgentStep(
                    index=int(raw.get("index") or 0),
                    thought_summary=str(raw.get("thought_summary") or ""),
                    tool=str(raw.get("tool") or ""),
                    args=dict(raw.get("args") or {}),
                    result_digest=str(raw.get("result_digest") or ""),
                    ok=bool(raw.get("ok")),
                    cost_tokens=int(raw.get("cost_tokens") or 0),
                    elapsed_ms=int(raw.get("elapsed_ms") or 0),
                    source_trust=str(raw.get("source_trust") or "internal"),
                )
            )
        return pad
