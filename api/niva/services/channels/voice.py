"""Voice STT/TTS helpers with low-confidence confirmation guard."""

from __future__ import annotations

import os
import re
import time
from typing import Any

from api.niva.services.channels.base import render_for
from api.niva.services.language import annotate_language

LOW_CONFIDENCE_THRESHOLD = 0.78
_WRITE_HINT_RE = re.compile(
    r"\b(add|create|delete|forget|send|email|move|cancel|pay|spent|log|remind|mark)\b",
    re.I,
)


def transcribe_audio(
    *,
    audio_bytes: bytes | None = None,
    transcript_hint: str = "",
    mime_type: str = "audio/webm",
    confidence_hint: float | None = None,
) -> dict[str, Any]:
    """Transcribe audio via Gemini when bytes are supplied, or normalize provided transcript."""
    if transcript_hint.strip() and not audio_bytes:
        conf = float(confidence_hint if confidence_hint is not None else 0.92)
        return {"ok": True, "transcript": transcript_hint.strip(), "confidence": conf}

    if not audio_bytes:
        return {"ok": False, "transcript": "", "confidence": 0.0, "error": "no_audio"}

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if api_key:
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=api_key)
            resp = client.models.generate_content(
                model=os.getenv("NIVA_STT_MODEL", "gemini-2.5-flash"),
                contents=[
                    "Transcribe this speech verbatim (may be English, Malayalam, or Manglish in Latin script). Output ONLY the transcript.",
                    types.Part.from_bytes(data=audio_bytes, mime_type=mime_type),
                ],
            )
            txt = (getattr(resp, "text", None) or "").strip()
            if txt:
                return {"ok": True, "transcript": txt, "confidence": 0.85}
        except Exception as exc:
            return {"ok": False, "transcript": "", "confidence": 0.0, "error": str(exc)[:160]}
    return {"ok": False, "transcript": "", "confidence": 0.0, "error": "stt_unavailable"}


def handle_voice_turn(
    user,
    *,
    transcript: str = "",
    audio_bytes: bytes | None = None,
    confidence: float | None = None,
    channel: str = "web_voice",
) -> dict[str, Any]:
    """Run STT -> confidence gate -> orchestrator -> voice-formatted reply."""
    from api.models import NivaVoiceSession
    from api.niva.services.orchestrator import process_message

    t0 = time.monotonic()
    stt = transcribe_audio(audio_bytes=audio_bytes, transcript_hint=transcript, confidence_hint=confidence)
    if not stt.get("ok"):
        return {"ok": False, "error": stt.get("error") or "stt_failed"}

    text = stt["transcript"]
    conf = float(stt["confidence"])
    lang_info = annotate_language(text, user=user)
    norm_text = lang_info.get("normalized_english_query") or text

    # Never act on a write command from a low-confidence transcript without confirmation.
    if conf < LOW_CONFIDENCE_THRESHOLD and _WRITE_HINT_RE.search(norm_text):
        confirm_reply = f"I heard: “{text}”. Did you want me to go ahead with that?"
        sess = NivaVoiceSession.objects.create(
            user=user,
            channel=channel[:24],
            language=lang_info.get("lang") or "en",
            transcript=text,
            stt_confidence=conf,
            pending_confirmation=True,
            reply_text=confirm_reply,
            latency_ms=int((time.monotonic() - t0) * 1000),
        )
        return {
            "ok": True,
            "session_id": sess.id,
            "transcript": text,
            "confidence": conf,
            "needs_confirmation": True,
            "reply": confirm_reply,
            "voice_text": render_for(confirm_reply, "voice"),
        }

    res = process_message(text, user=user, history=[])
    reply = str(res.get("reply") or "")
    voice_text = render_for(reply, "voice")
    sess = NivaVoiceSession.objects.create(
        user=user,
        channel=channel[:24],
        language=lang_info.get("lang") or "en",
        transcript=text,
        stt_confidence=conf,
        pending_confirmation=False,
        reply_text=voice_text,
        latency_ms=int((time.monotonic() - t0) * 1000),
    )
    return {
        "ok": True,
        "session_id": sess.id,
        "transcript": text,
        "confidence": conf,
        "needs_confirmation": False,
        "reply": reply,
        "voice_text": voice_text,
        "result": res,
    }
