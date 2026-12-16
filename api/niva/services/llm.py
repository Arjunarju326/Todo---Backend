"""Single place for Gemini text, JSON, embeddings, and function-calling via ``google-genai``.

Every call returns ``None`` / ``[]`` on failure (quota, network, no key) and logs
the error clearly so callers can surface honest error messages instead of
canned fake replies.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any

logger = logging.getLogger("niva.llm")

_blocked_until: float = 0.0
_BLOCK_SECONDS = 60
STATS: dict[str, int] = {
    "calls": 0,
    "failures": 0,
    "skipped": 0,
    "retries": 0,
    "fallbacks": 0,
}


def _api_key() -> str:
    from api.assistant_service import _env

    return _env("GEMINI_API_KEY")


def _model_name() -> str:
    from api.assistant_service import CHAT_MODEL

    return CHAT_MODEL


def _embed_model_name() -> str:
    from api.assistant_service import EMBED_MODEL

    return EMBED_MODEL


def available() -> bool:
    return bool(_api_key()) and time.time() >= _blocked_until


def _note_failure(exc: Exception, *, request_id: str = "") -> None:
    global _blocked_until
    text = str(exc)
    STATS["failures"] += 1
    if "429" in text or "RESOURCE_EXHAUSTED" in text or "quota" in text.lower():
        _blocked_until = time.time() + _BLOCK_SECONDS
    logger.warning("niva_llm failed request_id=%s err=%s", request_id or "-", text[:240])


def generate_text(
    prompt: str,
    *,
    system: str | None = None,
    temperature: float = 0.4,
    json_mode: bool = False,
    timeout: int = 40,
    model_name: str | None = None,
    request_id: str = "",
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
    except Exception as exc:  # noqa: BLE001
        _note_failure(exc, request_id=request_id)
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


def generate_function_calls(
    prompt: str,
    *,
    tools: list[Any],
    system: str | None = None,
    temperature: float = 0.1,
    timeout: int = 25,
    model_name: str | None = None,
    max_calls: int = 4,
    request_id: str = "",
) -> tuple[list[dict[str, Any]], str | None]:
    """Call Gemini with AUTO function calling via ``google-genai`` SDK.

    Returns ``(tool_plan, error_or_none)``.
    """
    if not available():
        STATS["skipped"] += 1
        return [], "gemini_unavailable"
    if not tools:
        return [], "no_tools"
    STATS["calls"] += 1
    key = _api_key()
    model = (model_name or "").strip() or os.getenv("NIVA_ROUTER_MODEL", "").strip() or _model_name()
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(
            api_key=key,
            http_options=types.HttpOptions(timeout=timeout * 1000),
        )
        cfg = types.GenerateContentConfig(
            tools=tools,
            tool_config=types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(mode="AUTO")
            ),
            temperature=temperature,
            system_instruction=system,
            thinking_config=types.ThinkingConfig(thinking_budget=0),
        )
        resp = client.models.generate_content(model=model, contents=prompt, config=cfg)
        plan: list[dict[str, Any]] = []
        fcs = getattr(resp, "function_calls", None) or []
        if not fcs:
            cands = getattr(resp, "candidates", None) or []
            if cands:
                parts = getattr(getattr(cands[0], "content", None), "parts", None) or []
                for p in parts:
                    fc = getattr(p, "function_call", None)
                    if fc:
                        fcs.append(fc)
        for fc in fcs[:max_calls]:
            name = getattr(fc, "name", None) or ""
            if not name:
                continue
            raw_args = getattr(fc, "args", None) or {}
            try:
                args = dict(raw_args)
            except Exception:
                args = {}
            plan.append({"name": name, "args": args})
        return plan, None
    except Exception as exc:  # noqa: BLE001
        _note_failure(exc, request_id=request_id)
        return [], f"{type(exc).__name__}: {str(exc)[:160]}"


def embed_texts(
    texts: list[str],
    *,
    task_type: str = "RETRIEVAL_DOCUMENT",
    dims: int = 768,
) -> list[list[float]]:
    if not available() or not texts:
        return [[] for _ in texts]
    key = _api_key()
    model = _embed_model_name()
    out: list[list[float]] = []
    try:
        from google import genai
        from google.genai import types

        client = genai.Client(api_key=key)
        for text in texts:
            try:
                res = client.models.embed_content(
                    model=model,
                    contents=(text or "")[:6000],
                    config=types.EmbedContentConfig(
                        task_type=task_type,
                        output_dimensionality=dims,
                    ),
                )
                embs = getattr(res, "embeddings", None) or []
                vec = list(getattr(embs[0], "values", []) or []) if embs else []
                out.append(vec)
            except Exception as exc:  # noqa: BLE001
                logger.warning("embed_content failed: %s", str(exc)[:160])
                out.append([])
        return out
    except Exception as exc:  # noqa: BLE001
        _note_failure(exc)
        return [[] for _ in texts]


def embed_query(text: str, *, dims: int = 768) -> list[float]:
    if not (text or "").strip():
        return []
    res = embed_texts([text], task_type="RETRIEVAL_QUERY", dims=dims)
    return res[0] if res else []
