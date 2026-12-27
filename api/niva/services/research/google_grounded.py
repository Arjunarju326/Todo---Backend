"""Gemini + Google Search grounding, shaped like the Tavily result dict.

Google Search grounding needs a Gemini plan that includes it (the free tier
returns 429). We therefore treat it as optional: on any failure we trip a
circuit breaker for an hour and the caller falls back to Tavily.
"""

from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger("niva.grounded")

_blocked_until: float = 0.0
_BLOCK_SECONDS = 3600


def grounded_search(query: str) -> dict[str, Any] | None:
    global _blocked_until
    q = (query or "").strip()
    if not q or time.time() < _blocked_until:
        return None
    try:
        from api.assistant_service import CHAT_MODEL, _env

        key = _env("GEMINI_API_KEY")
        if not key:
            return None
        from google import genai
        from google.genai import types

        client = genai.Client(
            api_key=key, http_options=types.HttpOptions(timeout=30_000)
        )
        resp = client.models.generate_content(
            model=CHAT_MODEL,
            contents=(
                f"{q}\n\nAnswer with the most recent facts only, as short bullet points. "
                "Do not invent anything."
            ),
            config=types.GenerateContentConfig(
                tools=[types.Tool(google_search=types.GoogleSearch())],
                temperature=0.2,
            ),
        )
        text = (resp.text or "").strip()
        results: list[dict[str, str]] = []
        cands = getattr(resp, "candidates", None) or []
        meta = getattr(cands[0], "grounding_metadata", None) if cands else None
        for chunk in getattr(meta, "grounding_chunks", None) or []:
            web = getattr(chunk, "web", None)
            uri = getattr(web, "uri", "") or ""
            if uri:
                results.append(
                    {
                        "title": (getattr(web, "title", "") or "Source")[:200],
                        "url": uri[:400],
                        "content": "",
                    }
                )
        if not text or not results:
            return None
        return {
            "answer": text[:1800],
            "results": results[:8],
            "query": q,
            "provider": "google",
        }
    except ImportError:
        return None
    except Exception as exc:  # noqa: BLE001
        _blocked_until = time.time() + _BLOCK_SECONDS
        logger.warning("grounded_search disabled for 1h: %s", str(exc)[:160])
        return None
