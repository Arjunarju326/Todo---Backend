"""Manglish / Malayalam language layer — detect, normalize, reply style."""

from __future__ import annotations

import logging
import re
from typing import Any

logger = logging.getLogger("niva.language")

# Glossary: Manglish (romanized Malayalam) → English for routing / tools / retrieval
MANGLISH_GLOSSARY: dict[str, str] = {
    "innu": "today",
    "nale": "tomorrow",
    "innale": "yesterday",
    "kazhinja aazhcha": "last week",
    "kazhinja azhcha": "last week",
    "kazhinja maasam": "last month",
    "ee aazhcha": "this week",
    "ee azhcha": "this week",
    "ee maasam": "this month",
    "ee masam": "this month",
    "chilavu": "expense",
    "chilavayi": "spent",
    "ethra": "how much",
    "enthokke": "what all",
    "enthu": "what",
    "enthaanu": "what is",
    "und": "have",
    "illa": "don't have",
    "cheyyanam": "need to do",
    "cheythu": "did",
    "cheythathu": "did",
    "sahayikkamo": "can you help",
    "sahayiikkamo": "can you help",
    "njan": "I",
    "ente": "my",
    "oru": "a",
    "task": "task",
    "tasks": "tasks",
    "ormikkane": "remember this",
    "aaranu": "who am I",
    "engane": "how",
    "enganeyundu": "how is it",
    "sheri": "okay",
}

MANGLISH_EXAMPLES: list[tuple[str, str]] = [
    ("innu enthokke task und?", "what all tasks do I have today?"),
    ("nale enthu cheyyanam?", "what do I need to do tomorrow?"),
    ("ente chilavu ee aazhcha engane und?", "how is my spending this week?"),
    ("ee maasam ethra chilavayi?", "how much did I spend this month?"),
    ("innale njan enthokke cheythu?", "what all did I do yesterday?"),
    ("food-inu ethra chilavu ee maasam?", "how much food expense this month?"),
    ("add expense 250 for lunch", "add expense 250 for lunch"),
    ("sahayikkamo plan my day", "can you help plan my day"),
]

_ML_SCRIPT = re.compile(r"[\u0D00-\u0D7F]")
# Exclude plain English loanwords ("task", "tasks") & generic English collision ("undo") from detection cues
_STRICT_MANGLISH_SINGLE = [
    k
    for k in sorted(MANGLISH_GLOSSARY.keys(), key=len, reverse=True)
    if " " not in k and k not in {"task", "tasks", "undo"}
]
_MANGLISH_CUES = re.compile(
    r"\b(" + "|".join(re.escape(k) for k in _STRICT_MANGLISH_SINGLE) + r")\b",
    re.I,
)
_MANGLISH_PARTICLES = re.compile(r"\b(anu|alle|aano|ndo|pattiche|sheri)\b", re.I)

_MALAYALAM_PHRASE_FALLBACKS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"ഇന്ന്.*ടാസ്ക|ടാസ്ക.*ഇന്ന്"), "what tasks do I have today?"),
    (re.compile(r"നാളെ.*ടാസ്ക|ടാസ്ക.*നാളെ"), "what tasks do I have tomorrow?"),
    (re.compile(r"ഈ\s*മാസം.*(ചെലവ്|ചിലവ്|ചെലവായി|സ്പെൻഡ്)"), "how much did I spend this month?"),
    (re.compile(r"ഇന്നലെ.*(ചെയ്തത്|ചെയ്തു)"), "what did I do yesterday?"),
    (re.compile(r"(ഇന്ന്|നാളെ).*പ്ലാൻ"), "plan my day"),
    (re.compile(r"ടാസ്കുകൾ|ടാസ്ക്"), "what are my tasks?"),
)


def _malayalam_script_to_english(raw: str) -> str:
    translated = _gemini_to_english(raw)
    if translated:
        return translated
    for rx, eng in _MALAYALAM_PHRASE_FALLBACKS:
        if rx.search(raw):
            return eng
    return raw


def detect_language(text: str) -> str:
    """Return en | manglish | ml without mislabeling plain English."""
    raw = (text or "").strip()
    if not raw:
        return "en"
    if _ML_SCRIPT.search(raw):
        return "ml"
    lower = raw.lower()
    words = re.findall(r"[a-z]+", lower)
    if not words:
        return "en"

    multi_hits = 0
    for phrase in MANGLISH_GLOSSARY:
        if " " in phrase and phrase in lower:
            multi_hits += 1
    if multi_hits >= 1:
        return "manglish"

    cue_hits = len(_MANGLISH_CUES.findall(lower))
    particle_hits = len(_MANGLISH_PARTICLES.findall(lower))
    total_hits = cue_hits + particle_hits
    if total_hits == 0:
        return "en"
    ratio = total_hits / max(1, len(words))
    # Require >=2 cues OR a meaningful Manglish density so stray loanwords never trigger Manglish
    if total_hits >= 2 or len(words) <= 4 or ratio >= 0.20:
        return "manglish"
    return "en"


def normalize_to_english(text: str) -> str:
    """Translate Manglish (glossary) or Malayalam script (LLM + fallback) to English for routing."""
    raw = (text or "").strip()
    if not raw:
        return raw
    lang = detect_language(raw)
    if lang == "ml":
        return _malayalam_script_to_english(raw)
    if lang == "en":
        return raw

    out = raw
    # Longer phrases first
    for manglish, english in sorted(MANGLISH_GLOSSARY.items(), key=lambda x: -len(x[0])):
        out = re.sub(
            rf"(?<!\w){re.escape(manglish)}(?!\w)",
            english,
            out,
            flags=re.I,
        )
    # food-inu → food
    out = re.sub(r"\b([a-z]+)-inu\b", r"\1", out, flags=re.I)
    out = re.sub(r"\s+", " ", out).strip()
    return out


def glossary_prompt_block() -> str:
    lines = ["Manglish glossary (romanized Malayalam → English):"]
    for k, v in MANGLISH_GLOSSARY.items():
        lines.append(f"- {k} = {v}")
    lines.append("Examples:")
    for src, eng in MANGLISH_EXAMPLES:
        lines.append(f'- "{src}" → "{eng}"')
    return "\n".join(lines)


def get_reply_language_setting(user) -> str:
    """auto | en | manglish"""
    if not user:
        return "auto"
    try:
        from api.models import NivaCompanionSettings

        obj = NivaCompanionSettings.objects.filter(user=user).first()
        if obj and getattr(obj, "reply_language", None):
            val = (obj.reply_language or "auto").strip().lower()
            if val in ("auto", "en", "english"):
                return "auto" if val == "auto" else "en"
            if val in ("manglish", "ml", "malayalam"):
                return "manglish" if val == "manglish" else "manglish"
            return val if val in ("auto", "en", "manglish") else "auto"
    except Exception:
        pass
    return "auto"


def resolve_reply_language(user, detected: str) -> str:
    setting = get_reply_language_setting(user)
    if setting == "en":
        return "en"
    if setting == "manglish":
        return "manglish"
    # auto
    if detected == "ml":
        return "ml"
    if detected == "manglish":
        return "manglish"
    return "en"


def annotate_language(
    message: str,
    *,
    user=None,
) -> dict[str, Any]:
    detected = detect_language(message)
    normalized = normalize_to_english(message)
    reply_lang = resolve_reply_language(user, detected)
    return {
        "lang": detected,
        "normalized_english_query": normalized,
        "reply_language": reply_lang,
    }


def localize_reply(
    english_reply: str,
    *,
    reply_language: str,
    user_message: str = "",
    preserve_facts: bool = False,
) -> str:
    """
    Keep English tool facts; rewrite tone/language when reply_language is manglish/ml.
    Numbers, ₹, and titles stay intact.
    """
    reply = (english_reply or "").strip()
    if not reply:
        return reply
    if reply_language in ("en", "", None):
        return reply
    if preserve_facts:
        # Tool output is authoritative. A second model call can invent amounts,
        # drop failures, or truncate records; only deterministic prefix swaps are safe.
        return _manglish_phrase_touch(reply) if reply_language == "manglish" else reply
    if reply_language == "manglish":
        # Cheap deterministic touch-ups for common openings; else Gemini
        touched = _manglish_phrase_touch(reply)
        if touched != reply:
            return touched
        return _gemini_localize(reply, target="manglish", user_message=user_message) or reply
    if reply_language == "ml":
        return _gemini_localize(reply, target="malayalam", user_message=user_message) or reply
    return reply


def _manglish_phrase_touch(reply: str) -> str:
    """Light Manglish flavor without losing facts — only safe prefix swaps."""
    replacements = [
        (r"^Done — ", "Sheri — "),
        (r"^Got it — ", "Okke, got it — "),
        (r"^For today, you ", "Innu nee "),
        (r"^For yesterday, you ", "Innale nee "),
        (r"^For this week, you ", "Ee aazhcha nee "),
        (r"^For this month, you ", "Ee maasam nee "),
        (r"^Spending for this month:", "Ee maasam chilavu:"),
        (r"^Spending for this week:", "Ee aazhcha chilavu:"),
        (r"^I don’t see any logged Dayflow activity for today\.", "Innu oru activity um kanunnilla."),
        (r"^I don’t see any logged Dayflow activity for yesterday\.", "Innale oru activity um kanunnilla."),
        (r"^No transactions found for this month\.", "Ee maasam oru transaction um illa."),
        (r"^No expenses logged for this month\.", "Ee maasam expense illa."),
    ]
    out = reply
    for pat, repl in replacements:
        new = re.sub(pat, repl, out)
        if new != out:
            return new
    return out


def _gemini_localize(reply: str, *, target: str, user_message: str = "") -> str | None:
    try:
        from api.niva.services import llm

        if not llm.available():
            return None
        style = (
            "romanized Malayalam mixed with English (Manglish). Natural, warm, short. "
            "Keep all numbers, ₹ amounts, task titles, and category names exactly as given."
            if target == "manglish"
            else "Malayalam script. Warm and short. Keep numbers, ₹ amounts, and English proper nouns unchanged."
        )
        prompt = (
            f"Rewrite this Dayflow assistant reply in {style}\n"
            f"User said: {user_message[:200]!r}\n"
            f"English reply:\n{reply[:1200]}\n\n"
            "Return ONLY the rewritten reply text, no quotes or preamble."
        )
        text = (llm.generate_text(prompt, temperature=0.3, timeout=20) or "").strip()
        if text.startswith('"') and text.endswith('"'):
            text = text[1:-1]
        return text[:2000] if text else None
    except Exception as exc:
        logger.debug("localize failed: %s", exc)
        return None


def normalize_memory_text(text: str) -> str:
    """Store memories as English-normalized text so both languages hit the same data."""
    raw = (text or "").strip()
    if not raw:
        return raw
    if detect_language(raw) == "en":
        return raw
    glossed = normalize_to_english(raw)
    # If still heavily non-English, try Gemini one-shot
    if detect_language(glossed) != "en" or glossed == raw:
        translated = _gemini_to_english(raw)
        if translated:
            return translated
    return glossed


def _gemini_to_english(text: str) -> str | None:
    try:
        from api.niva.services import llm

        if not llm.available():
            return None
        prompt = (
            "Translate this user memory/note into clear short English. "
            "Keep names and places. Return ONLY the English text.\n\n"
            f"{text[:800]}"
        )
        out = (llm.generate_text(prompt, temperature=0.1, timeout=20, model_name=llm.router_model()) or "").strip()
        return out[:1000] if out else None
    except Exception:
        return None
