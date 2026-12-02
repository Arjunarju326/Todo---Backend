"""One place that assembles Niva's "self-learned" prompt context.

  Patterns noticed in the user's data (insights)
  Knowledge Niva learned from the web (knowledge base)
  Mistakes to avoid (thumbs-down corrections)

Every part is best-effort — a failure here must never break a chat turn.
"""

from __future__ import annotations


def context_for_prompt(user, message: str, topics: tuple[str, ...] = ()) -> str:
    if user is None or not getattr(user, "is_authenticated", False):
        return ""
    parts: list[str] = []

    try:
        from api.niva.services.insights import insights_text

        t = insights_text(user, 5)
        if t:
            parts.append("Patterns noticed in the user's own data (use when relevant):\n" + t)
    except Exception:
        pass

    try:
        from api.niva.services.knowledge import FINANCE_TOPIC, knowledge_text

        query = message
        if "finance" in topics:
            query = f"{message} {FINANCE_TOPIC}"
        t = knowledge_text(user, query, limit=2)
        if t:
            parts.append(
                "Things you learned from the web earlier (reference only — verify anything important):\n"
                + t
            )
    except Exception:
        pass

    try:
        from api.niva.services.feedback import avoid_mistakes_text

        t = avoid_mistakes_text(user, message)
        if t:
            parts.append("Avoid these mistakes:\n" + t)
    except Exception:
        pass

    return "\n\n".join(parts)[:2400]
