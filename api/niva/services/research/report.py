"""Structured, cited markdown & JSON formatter for NivaResearchReport."""

from __future__ import annotations

from typing import Any

_DISCLAIMER_RE = (
    "medical",
    "health",
    "symptom",
    "medicine",
    "dosage",
    "legal",
    "tax",
    "law",
    "invest",
    "mutual fund",
    "stock",
    "sip",
    "loan",
    "insurance",
)


def needs_professional_disclaimer(query: str) -> bool:
    low = (query or "").lower()
    return any(tok in low for tok in _DISCLAIMER_RE)


def render_report_markdown(
    *,
    query: str,
    depth: str,
    researched_date: str,
    sources_count: int,
    overall_confidence: str,
    short_answer: str,
    findings: list[dict[str, Any]],
    disagreements: list[str],
    what_it_means_for_you: str,
    caveats: list[str],
    sources: list[dict[str, Any]],
) -> str:
    lines: list[str] = [
        f"# {query}",
        f"**Researched:** {researched_date} | **Depth:** {depth} | **Sources read:** {sources_count} | **Overall confidence:** {overall_confidence}",
        "",
        "## Short answer",
        short_answer or "No verified answer could be produced from the available sources.",
        "",
        "## Key findings",
    ]
    if findings:
        for i, f in enumerate(findings, 1):
            cites = "".join(f"[{idx}]" for idx in (f.get("citations") or []))
            lines.append(f"{i}. {f.get('text')} (confidence: {f.get('confidence', 'medium')}) {cites}".rstrip())
    else:
        lines.append("- No claims passed exact-quote verification.")

    if disagreements:
        lines.extend(["", "## Where sources disagree"])
        lines.extend(f"- {d}" for d in disagreements)

    if what_it_means_for_you:
        lines.extend(
            [
                "",
                "## What this means for you",
                "*(Personalized from your Dayflow context — separate from external sources)*",
                what_it_means_for_you,
            ]
        )

    if caveats:
        lines.extend(["", "## Caveats and unknowns"])
        lines.extend(f"- {c}" for c in caveats)

    if needs_professional_disclaimer(query):
        lines.extend(
            [
                "",
                "> *Note: This summary is for information only, not professional financial, legal, or medical advice.*",
            ]
        )

    lines.extend(["", "## Sources"])
    if sources:
        for idx, s in enumerate(sources, 1):
            pub = s.get("published_at") or "n.d."
            ret = str(s.get("retrieved_at") or "")[:10] or researched_date
            lines.append(f"[{idx}] {s.get('title') or s.get('domain')} - {s.get('domain', '')} - {pub} - retrieved {ret} ({s.get('url', '')})")
    else:
        lines.append("No external sources cited.")

    return "\n".join(lines).strip()
