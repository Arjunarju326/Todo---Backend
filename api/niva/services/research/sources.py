"""Multi-provider research source adapters, SSRF-safe page fetching, and source trust ranking."""

from __future__ import annotations

import html
import ipaddress
import re
import socket
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import requests
from django.utils import timezone

USER_AGENT = "DayflowNivaResearch/3.0 (+https://dayflow.app)"
MAX_FETCH_BYTES = 2 * 1024 * 1024  # 2 MB
FETCH_TIMEOUT_SEC = 8
MAX_REDIRECTS = 3

_TRACKING_PARAMS = frozenset(
    {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid", "ref"}
)

_DOMAIN_TRUST: dict[str, tuple[str, float]] = {
    "gov.in": ("government", 0.95),
    "rbi.org.in": ("government", 0.96),
    "sebi.gov.in": ("government", 0.96),
    "incometaxindia.gov.in": ("government", 0.95),
    "irdai.gov.in": ("government", 0.95),
    "amfiindia.com": ("finance_official", 0.95),
    "nseindia.com": ("finance_official", 0.94),
    "bseindia.com": ("finance_official", 0.94),
    "who.int": ("standards", 0.94),
    "nih.gov": ("government", 0.94),
    "wikipedia.org": ("encyclopedia", 0.78),
    "arxiv.org": ("academic", 0.88),
    "semanticscholar.org": ("academic", 0.86),
    "docs.python.org": ("vendor_docs", 0.90),
    "docs.djangoproject.com": ("vendor_docs", 0.90),
    "reuters.com": ("major_outlet", 0.84),
    "bbc.com": ("major_outlet", 0.82),
    "zerodha.com": ("finance_outlet", 0.85),
    "valueresearchonline.com": ("finance_outlet", 0.85),
    "moneycontrol.com": ("finance_outlet", 0.82),
    "livemint.com": ("major_outlet", 0.82),
    "economictimes.indiatimes.com": ("major_outlet", 0.81),
    "reddit.com": ("forum", 0.35),
    "quora.com": ("forum", 0.30),
}

_FINANCE_QUERY_RE = re.compile(
    r"\b(invest|investing|investment|sip|mutual funds?|nifty|sensex|ppf|nps|elss|"
    r"rupees?|inr|₹|lakh|crore|tax|itr|fd|fixed deposit|saving|savings|loan|emi|"
    r"insurance|credit card|bank|upi|demat|broker|portfolio|retire|budget|stock|shares)\b",
    re.I,
)
_SHOPPING_LOCAL_RE = re.compile(
    r"\b(buy|price|laptop|phone|mobile|best .+ to buy|under ₹?\d+|under rs|near me|"
    r"kochi|bangalore|chennai|mumbai|delhi|restaurant|hotel|flight|train|sale|review)\b",
    re.I,
)
_SCIENTIFIC_TECH_RE = re.compile(
    r"\b(algorithm|neural|transformer|llm|quantum|physics|chemistry|biology|mathematics|"
    r"theorem|proof|arxiv|paper|research paper|benchmark|kernel|protocol|cryptography|"
    r"machine learning|deep learning|genomics|clinical trial|medical study|protein|compiler)\b",
    re.I,
)
_REL_STOP = frozenset(
    {
        "the", "a", "an", "and", "or", "to", "of", "in", "on", "for", "is", "are", "was", "were",
        "be", "it", "this", "that", "with", "how", "what", "why", "when", "where", "which", "best",
        "way", "start", "guide", "research", "about", "into", "from", "your", "month", "monthly",
    }
)


def classify_query_topic(query: str) -> str:
    q = (query or "").strip()
    if _FINANCE_QUERY_RE.search(q):
        return "personal_finance"
    if _SHOPPING_LOCAL_RE.search(q):
        return "shopping_local"
    if _SCIENTIFIC_TECH_RE.search(q):
        return "technical_scientific"
    return "general"


def should_use_academic_adapter(query: str, *, allow_llm_check: bool = True) -> bool:
    """Gate arXiv/academic adapters to technical or scientific queries only."""
    topic = classify_query_topic(query)
    if topic in ("personal_finance", "shopping_local"):
        return False
    if topic == "technical_scientific":
        return True
    if re.search(r"\bindia\b", query or "", re.I) and not _SCIENTIFIC_TECH_RE.search(query or ""):
        return False
    if allow_llm_check:
        try:
            from api.niva.services import llm

            if llm.available():
                res = llm.generate_json(
                    f"Is this query specifically seeking academic or scientific research papers (physics, CS, math, biology)? "
                    f"Answer NO for personal finance, shopping, local practical advice.\nQuery: {query!r}\n"
                    f"Return ONLY JSON: {{\"academic\": true|false}}",
                    temperature=0.0,
                    timeout=6,
                    model_name=llm.router_model(),
                )
                if isinstance(res, dict) and "academic" in res:
                    return bool(res["academic"])
        except Exception:
            pass
    return False


def hit_relevance_score(hit: SourceHit, query: str) -> float:
    q_tokens = {w for w in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(w) > 2 and w not in _REL_STOP}
    if not q_tokens:
        return 0.5
    blob = f"{hit.title} {hit.snippet}".lower()
    b_tokens = set(re.findall(r"[a-z0-9]+", blob))
    hits = sum(1 for t in q_tokens if t in b_tokens or t in blob)
    return round(hits / max(1, len(q_tokens)), 3)


def filter_relevant_hits(hits: list[SourceHit], query: str, *, min_overlap: float = 0.12) -> list[SourceHit]:
    """Drop clearly off-topic hits before fetching full web pages."""
    topic = classify_query_topic(query)
    out: list[SourceHit] = []
    for h in hits:
        if topic in ("personal_finance", "shopping_local") and h.domain in ("arxiv.org", "semanticscholar.org"):
            continue
        if h.url.startswith("dayflow://"):
            if hit_relevance_score(h, query) > 0:
                out.append(h)
            continue
        if hit_relevance_score(h, query) >= min_overlap:
            out.append(h)
    return out


@dataclass
class SourceHit:
    title: str
    url: str
    snippet: str
    domain: str
    provider: str
    published_at: str = ""
    author: str = ""
    trust_score: float = 0.5
    domain_class: str = "unknown"
    is_forum: bool = False
    is_sponsored: bool = False


@dataclass
class FetchedPage:
    url: str
    title: str
    text: str
    retrieved_at: str
    content_hash: str
    author: str = ""
    published_at: str = ""


class SourceAdapter(Protocol):
    name: str

    def search(self, query: str, *, max_results: int = 5, recency_days: int | None = None, user=None) -> list[SourceHit]: ...


def canonicalize_url(url: str) -> str:
    try:
        parsed = urllib.parse.urlsplit((url or "").strip())
        if parsed.scheme not in ("http", "https") or not parsed.netloc:
            return ""
        q = [
            (k, v)
            for k, v in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
            if k.lower() not in _TRACKING_PARAMS
        ]
        clean_query = urllib.parse.urlencode(q)
        return urllib.parse.urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), parsed.path or "/", clean_query, ""))
    except Exception:
        return ""


def _domain_of(url: str) -> str:
    try:
        host = urllib.parse.urlsplit(url).hostname or ""
        return host.lower().removeprefix("www.")
    except Exception:
        return ""


def _is_public_ip(ip_str: str) -> bool:
    try:
        ip = ipaddress.ip_address(ip_str)
        return not (
            ip.is_private
            or ip.is_loopback
            or ip.is_link_local
            or ip.is_multicast
            or ip.is_reserved
            or ip.is_unspecified
        )
    except ValueError:
        return False


def validate_safe_url(url: str) -> tuple[bool, str]:
    """SSRF check: scheme must be http/https and all resolved DNS IPs must be public."""
    canon = canonicalize_url(url)
    if not canon:
        return False, "invalid_url"
    parsed = urllib.parse.urlsplit(canon)
    host = parsed.hostname or ""
    if not host or host in ("localhost",) or host.endswith(".local") or host.endswith(".internal"):
        return False, "blocked_host"
    # Direct IP literal check
    try:
        ipaddress.ip_address(host)
        if not _is_public_ip(host):
            return False, "private_ip"
        return True, canon
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), proto=socket.IPPROTO_TCP)
    except OSError:
        return False, "dns_failed"
    if not infos:
        return False, "dns_empty"
    for info in infos:
        ip_str = info[4][0]
        if not _is_public_ip(ip_str):
            return False, "private_ip_resolved"
    return True, canon


def _clean_html(raw_html: str) -> tuple[str, str]:
    """Strip scripts/styles/tags and extract title + readable main text."""
    title_m = re.search(r"<title[^>]*>(.*?)</title>", raw_html, re.I | re.S)
    title = html.unescape(re.sub(r"\s+", " ", title_m.group(1)).strip()) if title_m else ""
    body = re.sub(r"<(script|style|noscript|svg|nav|footer|header)[^>]*>.*?</\1>", " ", raw_html, flags=re.I | re.S)
    body = re.sub(r"<[^>]+>", " ", body)
    body = html.unescape(body)
    body = re.sub(r"\s+", " ", body).strip()
    return title[:250], body


def relevant_passage(text: str, query: str, *, max_chars: int = 9000) -> str:
    """Keep the most query-relevant passages rather than blind head truncation."""
    if len(text) <= max_chars:
        return text
    q_tokens = {w for w in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(w) > 2}
    if not q_tokens:
        return text[:max_chars]
    sentences = re.split(r"(?<=[.!?])\s+", text)
    scored: list[tuple[int, int, str]] = []
    for idx, sent in enumerate(sentences):
        low = sent.lower()
        hits = sum(1 for tok in q_tokens if tok in low)
        scored.append((hits, -idx, sent))
    scored.sort(reverse=True)
    chosen_indices: list[int] = []
    total = 0
    for hits, neg_idx, sent in scored:
        if total + len(sent) > max_chars:
            continue
        chosen_indices.append(-neg_idx)
        total += len(sent) + 1
    chosen_indices.sort()
    return " ".join(sentences[i] for i in chosen_indices)[:max_chars]


def fetch_page(url: str, *, query: str = "") -> FetchedPage | None:
    """Fetch a public web page safely with SSRF checks, redirect limit, and 2 MB cap."""
    import hashlib

    cur = url
    for _ in range(MAX_REDIRECTS + 1):
        ok, safe_url = validate_safe_url(cur)
        if not ok:
            return None
        try:
            resp = requests.get(
                safe_url,
                headers={"User-Agent": USER_AGENT},
                timeout=FETCH_TIMEOUT_SEC,
                allow_redirects=False,
                stream=True,
            )
        except Exception:
            return None
        if resp.status_code in (301, 302, 303, 307, 308):
            loc = resp.headers.get("Location") or ""
            resp.close()
            cur = urllib.parse.urljoin(safe_url, loc)
            continue
        if resp.status_code >= 400:
            resp.close()
            return None
        ctype = (resp.headers.get("Content-Type") or "").lower()
        if ctype and not any(t in ctype for t in ("text/", "html", "xml", "json")):
            resp.close()
            return None
        raw_bytes = bytearray()
        for chunk in resp.iter_content(chunk_size=16384):
            if not chunk:
                break
            raw_bytes.extend(chunk)
            if len(raw_bytes) >= MAX_FETCH_BYTES:
                break
        resp.close()
        raw_text = bytes(raw_bytes).decode(resp.encoding or "utf-8", errors="replace")
        title, text = _clean_html(raw_text) if "<" in raw_text else ("", raw_text.strip())
        if not text:
            return None
        trimmed = relevant_passage(text, query)
        return FetchedPage(
            url=safe_url,
            title=title,
            text=trimmed,
            retrieved_at=timezone.now().isoformat(),
            content_hash=hashlib.sha256(trimmed.encode("utf-8")).hexdigest()[:16],
        )
    return None


def classify_domain(domain: str) -> tuple[str, float]:
    d = (domain or "").lower()
    for suffix, pair in _DOMAIN_TRUST.items():
        if d == suffix or d.endswith("." + suffix):
            return pair
    if d.endswith(".gov") or d.endswith(".edu") or ".ac." in d:
        return ("academic_gov", 0.90)
    return ("unknown", 0.45)


def rank_sources(hits: list[SourceHit], *, query: str = "", corroboration_counts: dict[str, int] | None = None) -> list[SourceHit]:
    """Score sources on domain trust, query-type fit, corroboration, author/date, and query relevance."""
    q_tokens = {w for w in re.findall(r"[a-z0-9]+", (query or "").lower()) if len(w) > 2 and w not in _REL_STOP}
    topic = classify_query_topic(query)
    corr = corroboration_counts or {}
    ranked: list[SourceHit] = []
    for h in hits:
        d_class, d_score = classify_domain(h.domain)
        h.domain_class = d_class
        h.is_forum = d_class == "forum"
        blob = f"{h.title} {h.snippet}".lower()
        h.is_sponsored = bool(re.search(r"\b(sponsored|affiliate|partner content|paid post)\b", blob))
        rel = min(1.0, sum(1 for t in q_tokens if t in blob) / max(1, len(q_tokens))) if q_tokens else 0.5
        recency = 0.8 if h.published_at else 0.5
        meta_bonus = 1.0 if (h.author or h.published_at) else 0.3
        corr_score = min(1.0, corr.get(h.domain, 1) / 3.0)
        score = 0.35 * d_score + 0.25 * corr_score + 0.20 * recency + 0.10 * meta_bonus + 0.10 * rel

        # Topic-aware trust adjustment
        if topic == "personal_finance":
            if d_class in ("academic", "academic_gov"):
                score *= 0.45
            elif d_class in ("government", "finance_official", "finance_outlet", "major_outlet"):
                score += 0.12
        elif topic == "shopping_local" and d_class in ("academic", "academic_gov"):
            score *= 0.45

        if h.is_sponsored:
            score *= 0.6
        if h.is_forum:
            score *= 0.7
        h.trust_score = round(min(1.0, max(0.0, score)), 3)
        ranked.append(h)
    ranked.sort(key=lambda x: x.trust_score, reverse=True)
    return ranked


def dedupe_hits(hits: list[SourceHit]) -> list[SourceHit]:
    seen_urls: set[str] = set()
    seen_titles: set[str] = set()
    out: list[SourceHit] = []
    for h in hits:
        canon = canonicalize_url(h.url)
        if not canon:
            continue
        t_norm = re.sub(r"[^a-z0-9]+", " ", (h.title or "").lower()).strip()
        if canon in seen_urls or (t_norm and t_norm in seen_titles):
            continue
        h.url = canon
        if not h.domain:
            h.domain = _domain_of(canon)
        seen_urls.add(canon)
        if t_norm:
            seen_titles.add(t_norm)
        out.append(h)
    return out


class TavilyAdapter:
    name = "tavily"

    def search(self, query: str, *, max_results: int = 5, recency_days: int | None = None, user=None) -> list[SourceHit]:
        del recency_days
        from api.niva.services.research.filtering import filter_results
        from api.niva.services.research.tavily import search as tavily_search

        raw = tavily_search(query, user=user, topic="general", max_results=max_results)
        clean = filter_results(raw) if raw else None
        out: list[SourceHit] = []
        for r in (clean or {}).get("results") or []:
            url = str(r.get("url") or "")
            if not url:
                continue
            out.append(
                SourceHit(
                    title=str(r.get("title") or "")[:200],
                    url=url,
                    snippet=str(r.get("content") or "")[:500],
                    domain=_domain_of(url),
                    provider=self.name,
                    published_at=str(r.get("published_date") or ""),
                )
            )
        return out


class WikipediaAdapter:
    name = "wikipedia"

    def search(self, query: str, *, max_results: int = 3, recency_days: int | None = None, user=None) -> list[SourceHit]:
        del recency_days, user
        try:
            resp = requests.get(
                "https://en.wikipedia.org/w/api.php",
                params={"action": "query", "list": "search", "srsearch": query[:200], "format": "json", "srlimit": max_results},
                headers={"User-Agent": USER_AGENT},
                timeout=6,
            )
            if resp.status_code != 200:
                return []
            items = (resp.json().get("query") or {}).get("search") or []
            out: list[SourceHit] = []
            for it in items:
                title = str(it.get("title") or "")
                slug = urllib.parse.quote(title.replace(" ", "_"))
                snippet = re.sub(r"<[^>]+>", "", str(it.get("snippet") or ""))
                out.append(
                    SourceHit(
                        title=title,
                        url=f"https://en.wikipedia.org/wiki/{slug}",
                        snippet=html.unescape(snippet)[:400],
                        domain="en.wikipedia.org",
                        provider=self.name,
                    )
                )
            return out
        except Exception:
            return []


class ArxivAdapter:
    name = "arxiv"

    def search(self, query: str, *, max_results: int = 3, recency_days: int | None = None, user=None) -> list[SourceHit]:
        del recency_days, user
        try:
            resp = requests.get(
                "https://export.arxiv.org/api/query",
                params={"search_query": f"all:{query[:150]}", "start": 0, "max_results": max_results},
                headers={"User-Agent": USER_AGENT},
                timeout=6,
            )
            if resp.status_code != 200:
                return []
            entries = re.findall(r"<entry>(.*?)</entry>", resp.text, re.S)
            out: list[SourceHit] = []
            for entry in entries[:max_results]:
                title_m = re.search(r"<title>(.*?)</title>", entry, re.S)
                id_m = re.search(r"<id>(.*?)</id>", entry, re.S)
                sum_m = re.search(r"<summary>(.*?)</summary>", entry, re.S)
                pub_m = re.search(r"<published>(.*?)</published>", entry, re.S)
                if not id_m:
                    continue
                out.append(
                    SourceHit(
                        title=re.sub(r"\s+", " ", title_m.group(1)).strip()[:200] if title_m else "arXiv Paper",
                        url=id_m.group(1).strip(),
                        snippet=re.sub(r"\s+", " ", sum_m.group(1)).strip()[:400] if sum_m else "",
                        domain="arxiv.org",
                        provider=self.name,
                        published_at=pub_m.group(1).strip()[:10] if pub_m else "",
                    )
                )
            return out
        except Exception:
            return []


class NotesAdapter:
    name = "user_notes"

    def search(self, query: str, *, max_results: int = 3, recency_days: int | None = None, user=None) -> list[SourceHit]:
        del recency_days
        if not user or not getattr(user, "is_authenticated", False):
            return []
        try:
            from api.niva.services.rag.retrieve import hybrid_retrieve

            hits = hybrid_retrieve(query, user=user, limit=max_results)
            return [
                SourceHit(
                    title=f"[Your note] {h.chunk.title}",
                    url=f"dayflow://note/{h.chunk.source_id}",
                    snippet=h.chunk.content[:350],
                    domain="dayflow.internal",
                    provider=self.name,
                    trust_score=0.9,
                    domain_class="internal_user",
                )
                for h in hits
            ]
        except Exception:
            return []


DEFAULT_ADAPTERS: tuple[SourceAdapter, ...] = (
    TavilyAdapter(),
    WikipediaAdapter(),
    ArxivAdapter(),
    NotesAdapter(),
)
