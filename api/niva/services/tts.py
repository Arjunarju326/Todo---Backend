"""Niva audio replies: speech cleanup, Gemini TTS, per-user cache, and daily audio cap."""

from __future__ import annotations

import hashlib
import io
import logging
import os
import re
import shutil
import subprocess
import time
import wave
from pathlib import Path
from typing import Any

from django.conf import settings as dj_settings

logger = logging.getLogger("niva.tts")

SAMPLE_RATE = 24000
FULL_READ_MAX_CHARS = 600
WORDS_PER_SECOND = 2.6
CACHE_DAYS = 7

STYLE_PROMPT = (
    "Read this aloud in a warm, clear Indian English voice at a natural, relaxed pace. "
    "Some words may be Malayalam written in English letters; pronounce them like a native Kerala speaker"
)

_LEXICON = {
    r"\bvs\.?\b": "versus",
    r"\be\.g\.": "for example",
    r"\bi\.e\.": "that is",
    r"\betc\.": "and so on",
    r"\bDBMS\b": "D B M S",
    r"\bAPI\b": "A P I",
    r"\bIST\b": "Indian time",
}
_EMOJI_RE = re.compile(
    "[\U0001F000-\U0001FAFF\U00002600-\U000027BF\U0001F1E6-\U0001F1FF\u200d\ufe0f\u2190-\u21ff\u2300-\u23ff\u2b00-\u2bff]+"
)


def to_spoken(text: str) -> str:
    """Turn a chat reply into speakable text: no markdown, links, code, tables, or emojis."""
    t = text or ""
    notes: list[str] = []
    if re.search(r"```", t):
        t = re.sub(r"```.*?```", " ", t, flags=re.S)
        notes.append("I've left the code in the chat.")
    if re.search(r"(?m)^\s*\|.*\|\s*$", t):
        t = re.sub(r"(?m)^\s*\|.*\|\s*$\n?", "", t)
        notes.append("The table is in the chat.")
    t = re.sub(r"\[([^\]]+)\]\((https?://[^)\s]+)\)", r"\1", t)
    if re.search(r"https?://\S+|www\.\S+", t):
        t = re.sub(r"https?://\S+|www\.\S+", "", t)
        notes.append("I've put the link in the chat.")
    t = re.sub(r"\[\d+(?:,\s*\d+)*\]", "", t)
    t = re.sub(r"`([^`]*)`", r"\1", t)
    t = re.sub(r"(?m)^#{1,6}\s*", "", t)
    t = re.sub(r"\*\*(.+?)\*\*|__(.+?)__", lambda m: m.group(1) or m.group(2), t)
    t = re.sub(r"(?<!\w)[*_](\S[^*_]*?)[*_](?!\w)", r"\1", t)
    t = re.sub(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+(.+?)\s*$", lambda m: m.group(1).rstrip(".;:") + ".", t)
    t = _EMOJI_RE.sub("", t)
    t = re.sub(r"₹\s?([\d,]+(?:\.\d+)?)", r"\1 rupees", t)
    t = re.sub(r"Rs\.?\s?([\d,]+(?:\.\d+)?)", r"\1 rupees", t)
    t = re.sub(r"(\d)\s?%", r"\1 percent", t)
    t = re.sub(r"(\d)\s?[-–]\s?(\d)", r"\1 to \2", t)
    t = t.replace("&", " and ").replace("→", " then ").replace("·", ", ")
    for pat, rep in _LEXICON.items():
        t = re.sub(pat, rep, t, flags=re.I if pat.islower() else 0)
    t = re.sub(r"[>#*_~|]+", " ", t)
    t = re.sub(r"\s*\n+\s*", " ", t)
    t = re.sub(r"\s{2,}", " ", t).strip()
    t = re.sub(r"\s+([.,!?])", r"\1", t)
    t = re.sub(r"\.{2,}", ".", t)
    if notes:
        t = (t + " " + " ".join(dict.fromkeys(notes))).strip()
    return t


def spoken_version(text: str) -> tuple[str, bool]:
    """Return (speech, summarized). Long replies become the first sentences plus a pointer to the chat."""
    spoken = to_spoken(text)
    if len(spoken) <= FULL_READ_MAX_CHARS:
        return spoken, False
    sentences = re.split(r"(?<=[.!?])\s+", spoken)
    out = ""
    for s in sentences:
        if len(out) + len(s) > 320:
            break
        out = f"{out} {s}".strip()
    if not out:
        out = spoken[:300].rsplit(" ", 1)[0] + "."
    return f"{out} The full answer is in the chat.", True


def estimate_seconds(spoken: str) -> int:
    return max(1, int(len(spoken.split()) / WORDS_PER_SECOND) + 1)


# ---------------------------------------------------------------- audio plumbing


def pcm_to_wav(pcm: bytes, rate: int = SAMPLE_RATE) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes(pcm)
    return buf.getvalue()


def to_ogg_opus(audio: bytes) -> bytes | None:
    """Convert any audio ffmpeg understands into Telegram-ready OGG/Opus."""
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        return None
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-ac", "1", "-ar", "48000",
             "-c:a", "libopus", "-b:a", "32k", "-f", "ogg", "pipe:1"],
            input=audio,
            capture_output=True,
            timeout=30,
        )
        return proc.stdout if proc.returncode == 0 and proc.stdout else None
    except Exception as exc:
        logger.warning("ffmpeg opus conversion failed: %s", exc)
        return None


def synthesize(spoken: str) -> tuple[bytes, str]:
    """Ask the Gemini audio model to read ``spoken``; returns (audio bytes, mime). Raises on failure."""
    from google import genai
    from google.genai import types

    api_key = os.getenv("GEMINI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("tts_unavailable")
    client = genai.Client(api_key=api_key)
    resp = client.models.generate_content(
        model=os.getenv("NIVA_TTS_MODEL", "gemini-omni-1.2-flash"),
        contents=f"{STYLE_PROMPT}. Say exactly this and nothing else: {spoken}",
        config=types.GenerateContentConfig(response_modalities=["AUDIO"]),
    )
    for cand in getattr(resp, "candidates", None) or []:
        for part in getattr(getattr(cand, "content", None), "parts", None) or []:
            inline = getattr(part, "inline_data", None)
            if inline is not None and getattr(inline, "data", None):
                return inline.data, str(getattr(inline, "mime_type", "") or "audio/L16;rate=24000")
    raise RuntimeError("tts_empty")


def normalize_audio(data: bytes, mime: str) -> tuple[bytes, str, int | None]:
    """Raw PCM becomes WAV; WAV and compressed formats pass through. Returns (bytes, mime, seconds)."""
    low = mime.lower()
    if "l16" in low or "pcm" in low:
        m = re.search(r"rate=(\d+)", low)
        rate = int(m.group(1)) if m else SAMPLE_RATE
        return pcm_to_wav(data, rate), "audio/wav", max(1, round(len(data) / (rate * 2)))
    if "wav" in low:
        try:
            with wave.open(io.BytesIO(data)) as wf:
                return data, "audio/wav", max(1, round(wf.getnframes() / wf.getframerate()))
        except wave.Error:
            return data, "audio/wav", None
    return data, mime, None


def _cache_root() -> Path:
    root = Path(os.getenv("NIVA_TTS_CACHE_DIR", "") or Path(dj_settings.BASE_DIR) / "niva_tts_cache")
    root.mkdir(parents=True, exist_ok=True)
    return root


def _cache_path(user_id: int, spoken: str, ext: str) -> Path:
    key = "|".join([spoken, os.getenv("NIVA_TTS_MODEL", "")])
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()[:40]
    folder = _cache_root() / str(int(user_id))
    folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{digest}.{ext}"


def _cached(user_id: int, spoken: str, fmt: str) -> Path | None:
    exts = ("ogg",) if fmt == "ogg" else ("wav", "mp3")
    for ext in exts:
        path = _cache_path(user_id, spoken, ext)
        if path.exists():
            return path
    return None


def purge_tts_cache(days: int = CACHE_DAYS) -> int:
    cutoff = time.time() - days * 86400
    removed = 0
    for path in _cache_root().glob("*/*"):
        try:
            if path.stat().st_mtime < cutoff:
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def delete_user_audio(user) -> int:
    folder = _cache_root() / str(int(getattr(user, "id", 0) or 0))
    if not folder.exists():
        return 0
    count = sum(1 for _ in folder.iterdir())
    shutil.rmtree(folder, ignore_errors=True)
    return count


# ---------------------------------------------------------------- public API

_EXT = {"audio/wav": "wav", "audio/ogg": "ogg", "audio/mpeg": "mp3"}


def speak(user, text: str, *, fmt: str = "wav", channel: str = "web") -> dict[str, Any]:
    """Speak Niva's reply. Returns {ok, audio, mime, duration_s, summarized, cached} or {ok: False, user_message}."""
    from api.niva.flags import user_flag
    from api.niva.services.usage import audio_seconds_left, record_usage

    if not user_flag(user, "NIVA_AUDIO_REPLIES"):
        return {"ok": False, "reason": "disabled", "user_message": ""}
    spoken, summarized = spoken_version(text)
    if not spoken:
        return {"ok": False, "reason": "empty", "user_message": ""}

    cached = _cached(user.id, spoken, fmt)
    if cached is not None:
        os.utime(cached, None)
        mime = {v: k for k, v in _EXT.items()}.get(cached.suffix[1:], "audio/wav")
        return {"ok": True, "audio": cached.read_bytes(), "mime": mime, "duration_s": None, "summarized": summarized, "cached": True}

    estimate = estimate_seconds(spoken)
    if estimate > audio_seconds_left(user):
        return {
            "ok": False,
            "reason": "cap",
            "user_message": "I've used today's audio limit, so replies stay as text until midnight. "
            "(Innathe audio limit theernnu – raathri vare text aayi marupadi tharam.)",
        }
    try:
        raw, raw_mime = synthesize(spoken)
    except Exception as exc:
        logger.warning("tts failed user=%s err=%s %s", getattr(user, "id", None), type(exc).__name__, str(exc)[:160])
        return {"ok": False, "reason": "tts_failed", "user_message": "I couldn't make audio this time, so here's the text."}

    data, mime, duration = normalize_audio(raw, raw_mime)
    record_usage(user, kind="audio", amount=duration or estimate)
    if fmt == "ogg":
        ogg = to_ogg_opus(data)
        if ogg is None:
            return {"ok": False, "reason": "no_ffmpeg", "user_message": ""}
        data, mime = ogg, "audio/ogg"
    ext = _EXT.get(mime.split(";")[0], "bin")
    try:
        _cache_path(user.id, spoken, ext).write_bytes(data)
    except OSError:
        pass
    return {"ok": True, "audio": data, "mime": mime, "duration_s": duration, "summarized": summarized, "cached": False}
