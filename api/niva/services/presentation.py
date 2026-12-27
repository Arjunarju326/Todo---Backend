"""Deterministic media replies and filtering of private implementation details."""

from __future__ import annotations

import re
from typing import Any

from api.niva.services.safety import _SECRET_PATTERNS

_MEDIA_WORD = r"(?:photo(?:graph)?s?|pictures?|pics?|images?|avatars?|avathars?|selfie|portrait)"
_NIVA_MEDIA = re.compile(
    rf"\b(?:your|ninte|ningalude|niva['’]?s?|smrti['’]?s?)\s+(?:own\s+|niva\s+|smrti\s+)?{_MEDIA_WORD}\b"
    rf"|\b{_MEDIA_WORD}\s+(?:of\s+(?:the\s+)?)?(?:you|yourself|niva|smrti)\b", re.I,
)
_INTERNAL_URL = re.compile(
    r"https?://[^\s/`<>\"']+/api/[^\s`<>\"']*"
    r"|https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0)(?::\d+)?[^\s`<>\"']*"
    r"|(?<![\w.])/api/[^\s`<>\"']*", re.I,
)


def avatar_reply(message: str) -> dict[str, Any] | None:
    if not _NIVA_MEDIA.search(message or ""):
        return None
    reply = "Here I am — this is my Niva avatar."
    return {
        "success": True, "reply": reply, "response": reply,
        "intent": "assistant.avatar", "response_type": "image",
        "attachments": [{"type": "image", "url": "/images/assistant/smrti-default.webp", "alt": "Niva's avatar"}],
        "data": {}, "sources": [], "actions": [], "tasksCreated": False, "tasks": [],
        "assistant": "Niva",
    }


def protect_public_response(result: dict[str, Any]) -> dict[str, Any]:
    """Apply one output boundary to tool, model, and fallback replies."""
    def clean(value):
        if isinstance(value, str):
            for pattern in _SECRET_PATTERNS:
                value = pattern.sub("[private detail]", value)
            return _INTERNAL_URL.sub("the Dayflow app", value)
        if isinstance(value, list):
            return [clean(item) for item in value]
        if isinstance(value, dict):
            return {
                key: "[private detail]" if re.fullmatch(
                    r"password|secret|api_key|access_token|refresh_token|authorization|client_secret|private_key", str(key), re.I,
                ) else clean(item)
                for key, item in value.items()
            }
        return value

    return clean(result)
