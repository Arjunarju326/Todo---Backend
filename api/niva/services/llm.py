"""Single place for Gemini text/JSON calls used by new Niva features.

Prefers the current ``google-genai`` SDK and falls back to the legacy
``google-generativeai`` package so the app keeps working either way.
Every call returns ``None`` on failure (quota, network, no key) so callers
can fall back to deterministic replies instead of crashing.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any

logger = logging.getLogger("niva.llm")

# After a quota / auth failure, stop hammering the API for a short while.
_blocked_until: float = 0.0
# Free-tier Gemini allows ~15 requests/minute, so back off for a full minute.
_BLOCK_SECONDS = 60
STATS: dict[str, int] = {"calls": 0, "failures": 0, "skipped": 0}


def install_legacy_guard() -> None:
    """Share the quota back-off with older code paths that call ``google.generativeai`` directly.

    Without this, every router / doubt / language helper keeps firing doomed requests (and
    waiting on their timeouts) after the quota is already exhausted.
    """
    try:
        import google.generativeai as old
    except Exception:  # noqa: BLE001
        return
    cls = old.GenerativeModel
    if getattr(cls.generate_content, "_niva_guard", False):
        return
    original = cls.generate_content

    def guarded(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        if time.time() < _blocked_until:
            STATS["skipped"] += 1
            raise RuntimeError("429 RESOURCE_EXHAUSTED — skipped (Niva shared back-off)")
        STATS["calls"] += 1
        try:
            return original(self, *args, **kwargs)
        except Exception as exc:  # noqa: BLE001
            _note_failure(exc)
            raise

    guarded._niva_guard = True  # type: ignore[attr-defined]
    cls.generate_content = guarded  # type: ignore[method-assign]


def _api_key() -> str:
    from api.assistant_service import _env

    return _env("GEMINI_API_KEY")


def _model_name() -> str:
    from api.assistant_service import CHAT_MODEL

    return CHAT_MODEL


def available() -> bool:
    return bool(_api_key()) and time.time() >= _blocked_until


def _note_failure(exc: Exception) -> None:
    global _blocked_until
    text = str(exc)
    STATS["failures"] += 1
    if "429" in text or "RESOURCE_EXHAUSTED" in text or "quota" in text.lower():
        _blocked_until = time.time() + _BLOCK_SECONDS
    logger.warning("niva_llm failed: %s", text[:200])


def generate_text(
    prompt: str,
    *,
    system: str | None = None,
    temperature: float = 0.4,
    json_mode: bool = False,
    timeout: int = 40,
    model_name: str | None = None,
) -> str | None:
    if not available():
        STATS["skipped"] += 1
        return None
    STATS["calls"] += 1
    key = _api_key()
    model = (model_name or "").strip() or _model_name()
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(timeout=timeout * 1000),
        )
        cfg: dict[str, Any] = {
            "temperature": temperature,
            "thinking_config": types.ThinkingConfig(thinking_budget=0),
        }
        if system:
            cfg["system_instruction"] = system
        if json_mode:
            cfg["response_mime_type"] = "application/json"
        resp = client.models.generate_content(
            model=model,
            contents=prompt,
            config=types.GenerateContentConfig(**cfg),
        )
        return (resp.text or "").strip() or None
    except ImportError:
        pass
    except Exception as exc:  # noqa: BLE001
        _note_failure(exc)
        return None

    try:  # legacy SDK
        import google.generativeai as genai_old

        genai_old.configure(api_key=key)
        gen_cfg: dict[str, Any] = {"temperature": temperature}
        if json_mode:
            gen_cfg["response_mime_type"] = "application/json"
        m = genai_old.GenerativeModel(
            model, system_instruction=system, generation_config=gen_cfg
        )
        resp = m.generate_content(prompt, request_options={"timeout": timeout})
        return (getattr(resp, "text", "") or "").strip() or None
    except Exception as exc:  # noqa: BLE001
        _note_failure(exc)
        return None


def parse_json(text: str | None) -> Any:
    """Parse a JSON object/array out of model text (tolerates fences)."""
    if not text:
        return None
    cleaned = re.sub(r"^```(?:json)?\s*", "", text.strip(), flags=re.I)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    try:
        return json.loads(cleaned)
    except Exception:
        pass
    for pat in (r"\{[\s\S]*\}", r"\[[\s\S]*\]"):
        m = re.search(pat, cleaned)
        if m:
            raw = re.sub(r",\s*([}\]])", r"\1", m.group(0))
            try:
                return json.loads(raw)
            except Exception:
                continue
    return None


def generate_json(prompt: str, **kwargs: Any) -> Any:
    return parse_json(generate_text(prompt, json_mode=True, **kwargs))
