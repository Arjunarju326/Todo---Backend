from __future__ import annotations

import re
from typing import Any

from django.utils import timezone

from api.niva.services import llm
from api.niva.services.research.citations import build_citations, format_research_reply
from api.niva.services.research.filtering import filter_results
from api.niva.services.research.router import topic_for
from api.niva.services.research.tavily import search

_NEWS_NOISE = re.compile(
    r"\b(what'?s|whats|what is|tell me|give me|show me|show|check|get|fetch|find|any|"
    r"the|a|an|me|please|niva|today'?s?|todays|tonight|now|right now|latest|recent|"
    r"current|breaking|top|new|news|headlines?|updates?|about|on|for|in|from|of|"
    r"google|search|online|web|happening|going on|is|are|do|you|have|there|"
    r"can|could|you|i|want|to|know|see|read)\b",
    re.I,
)


def news_query_for(message: str, *, location: str = "") -> str:
    """Turn 'today's news' / 'tech news' / 'news about ISRO' into a search query."""
    topic = _NEWS_NOISE.sub(" ", message or "")
    topic = re.sub(r"[^\w\- ]+", " ", topic)
    topic = re.sub(r"\s+", " ", topic).strip()
    if not topic:
        region = "India" if not location or "india" in location.lower() else location
        return f"top news headlines today {region}"
    return f"{topic} news today"


def _llm_summary(
    web: dict[str, Any], *, kind: str, question: str, user_name: str
) -> str | None:
    if not llm.available():
        return None
    blocks = []
    if web.get("answer"):
        blocks.append(f"Search summary: {web['answer'][:1500]}")
    for i, r in enumerate((web.get("results") or [])[:6], 1):
        blocks.append(
            f"[{i}] {r.get('title') or ''}: {(r.get('content') or '')[:400]}"
        )
    today = timezone.localtime().strftime("%A %d %B %Y")
    style = (
        "Give 4-6 bullets (• headline — one short line why it matters). "
        if kind == "news"
        else "Answer directly in 3-6 short sentences or bullets. "
    )
    text = llm.generate_text(
        f"""You are Niva, {user_name}'s personal AI agent. Today is {today}.
The user asked: {question!r}
Below are LIVE web results. Use ONLY these facts — never invent headlines, numbers or dates.
If the results are thin or not about today, say so plainly.

{chr(10).join(blocks)}

{style}Talk like a helpful friend, not a press release. Do not paste URLs (sources are shown separately).
End with one short offer to go deeper on something specific.""",
        temperature=0.35,
        timeout=35,
    )
    return text


def _package(
    web: dict[str, Any], *, kind: str, question: str, profile: dict[str, str]
) -> dict[str, Any]:
    name = profile.get("user_name") or "there"
    reply = _llm_summary(web, kind=kind, question=question, user_name=name)
    if not reply:
        reply = format_research_reply(web, user_name=name)
    return {
        "ok": True,
        "user_message": reply,
        "response_type": "news" if kind == "news" else "research",
        "sources": build_citations(web),
        "data": {
            "query": web.get("query"),
            "cached": web.get("cached", False),
            "provider": web.get("provider") or "tavily",
        },
        "webSearch": True,
    }


def web_search(*, user, message: str, intent: dict[str, Any], draft_task=None) -> dict[str, Any]:
    from api.assistant_service import get_profile

    profile = get_profile(user)
    q = (
        (intent.get("entities") or {}).get("query")
        or intent.get("normalized_english_query")
        or message
    )
    topic = topic_for(q, intent.get("primary_intent") or "")
    raw = search(q, user=user, topic=topic, max_results=5)
    web = filter_results(raw)
    if not web or (not web.get("answer") and not web.get("results")):
        return {
            "ok": False,
            "user_message": "I couldn’t reach live search right now. Try again in a moment.",
            "response_type": "error",
        }
    return _package(web, kind="web", question=message or q, profile=profile)


def news_search(*, user, message: str, intent: dict[str, Any], draft_task=None) -> dict[str, Any]:
    from api.assistant_service import get_profile

    profile = get_profile(user)
    seed = (
        (intent.get("entities") or {}).get("query")
        or intent.get("normalized_english_query")
        or message
        or ""
    )
    q = news_query_for(str(seed), location=profile.get("location") or "")
    raw = search(q, user=user, topic="news", max_results=6)
    web = filter_results(raw)
    if not web or (not web.get("answer") and not web.get("results")):
        return {
            "ok": False,
            "user_message": (
                "I couldn’t fetch live news right now, so I won’t guess. "
                "Try again in a minute."
            ),
            "response_type": "error",
        }
    return _package(web, kind="news", question=message or q, profile=profile)


def headline_cards(user, *, limit: int = 4) -> list[dict[str, str]]:
    """Live headline cards for the Smrti 'Latest News' panel."""
    from api.assistant_service import get_profile

    profile = get_profile(user)
    q = news_query_for("", location=profile.get("location") or "")
    web = filter_results(search(q, user=user, topic="news", max_results=8, cache_ttl_minutes=45))
    cards: list[dict[str, str]] = []
    for r in (web or {}).get("results") or []:
        title = (r.get("title") or "").strip()
        if not title or not r.get("url"):
            continue
        cards.append(
            {
                "title": title[:140],
                "blurb": (r.get("content") or "")[:160].strip(),
                "url": r["url"],
            }
        )
        if len(cards) >= limit:
            break
    return cards
