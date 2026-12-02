from __future__ import annotations

import re
from typing import Any


def build_citations(web: dict[str, Any] | None) -> list[dict[str, str]]:
    if not web:
        return []
    out = []
    for r in web.get("results") or []:
        url = (r.get("url") or "").strip()
        if not url:
            continue
        out.append({"title": (r.get("title") or "Source")[:200], "url": url})
    return out


_UNHELPFUL_ANSWER = re.compile(
    r"\b(sources?|results?|articles?)\b.{0,40}\b(do(es)? not|don'?t|cannot|can'?t|no)\b.{0,30}"
    r"\b(provide|contain|mention|include|have|specific|information|address)\b",
    re.I,
)


def clean_snippet(text: str | None, limit: int = 180) -> str:
    """Make raw page text readable: drop markdown/JSON/image noise, keep whole sentences."""
    t = text or ""
    if t.lstrip().startswith(("{", "[")):  # raw JSON (weather APIs etc.)
        return ""
    t = re.sub(r"!?\[[^\]]*\]\([^)]*\)", " ", t)  # markdown links / images
    t = re.sub(r"\bImage\s*\d+\s*:[^\n]*", " ", t)
    t = re.sub(r"^#{1,6}\s*", " ", t, flags=re.M)  # headings
    t = re.sub(r"https?://\S+", " ", t)
    t = re.sub(r"[*_`>|]+", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" -–—:")
    if len(t) <= limit:
        return t
    cut = t[:limit]
    # Prefer ending on a sentence boundary, else on a word boundary.
    m = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    if m >= 60:
        return cut[: m + 1]
    return cut.rsplit(" ", 1)[0].rstrip(",;:") + "…"


def useful_answer(answer: str | None) -> str:
    a = (answer or "").strip()
    if not a or _UNHELPFUL_ANSWER.search(a):
        return ""
    return a


def format_research_reply(web: dict[str, Any], *, user_name: str = "there") -> str:
    parts = [f"Here’s what I found online, {user_name}:"]
    answer = useful_answer(web.get("answer"))
    if answer:
        parts.append(answer)
    shown = 0
    for r in web.get("results") or []:
        if shown >= 4:
            break
        title = clean_snippet(r.get("title"), 110) or "Source"
        snippet = clean_snippet(r.get("content"), 170)
        if snippet.lower().startswith(title.lower()[:40]):
            snippet = ""
        url = r.get("url") or ""
        if not snippet and not title:
            continue
        line = f"• {title}" + (f" — {snippet}" if snippet else "")
        if url:
            line += f"\n  {url}"
        parts.append(line)
        shown += 1
    if len(parts) == 1:
        parts.append("I couldn’t get useful search hits — try a more specific question.")
    return "\n".join(parts)
