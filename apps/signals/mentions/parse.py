"""Read DataForSEO LLM Mentions responses into plain dicts. Pure.

Answers and sources are third-party content: stored as plain text, never rendered as HTML."""

from __future__ import annotations

import re
from decimal import Decimal

from .market import domain_of

EXCERPT_CHARS = 600
QUESTION_CHARS = 500
MAX_SOURCES = 10

_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_MD_MARKS = re.compile(r"[*_`#|]+")
_MD_QUOTE = re.compile(r"(?m)^\s*>+")
_SPACE = re.compile(r"\s+")


def _result(body: dict) -> dict:
    tasks = body.get("tasks") or [{}]
    return (tasks[0].get("result") or [{}])[0] or {}


def call_cost(body: dict) -> Decimal:
    tasks = body.get("tasks") or [{}]
    return Decimal(str(tasks[0].get("cost") or body.get("cost") or 0))


def _metric(row: dict | None) -> dict:
    row = row or {}
    return {
        "mentions": int(row.get("mentions") or 0),
        "ai_search_volume": int(row.get("ai_search_volume") or 0),
    }


def _entry(total: dict | None, platform_rows: list | None) -> dict:
    platforms = {str(r.get("key")): _metric(r) for r in platform_rows or [] if r.get("key")}
    return {**_metric(total), "platforms": platforms}


def totals_from(body: dict, brand: str) -> dict[str, dict]:
    """{domain: {mentions, ai_search_volume, platforms}} from target_metrics (the brand
    alone) or multi_target_metrics (one item per keyed target)."""
    result = _result(body)
    items = result.get("items") or []
    if items:
        return {str(i.get("key")): _entry(i.get("total"), i.get("platform")) for i in items if i.get("key")}
    agg = result.get("aggregated_metrics") or {}
    return {brand: _entry(agg.get("total"), agg.get("platform"))}


def merge_totals(into: dict[str, dict], more: dict[str, dict]) -> dict[str, dict]:
    """Add one platform's totals to another's (non-US brands get two sets)."""
    merged = {k: {**v, "platforms": dict(v["platforms"])} for k, v in into.items()}
    for domain, entry in more.items():
        cur = merged.setdefault(domain, {"mentions": 0, "ai_search_volume": 0, "platforms": {}})
        cur["mentions"] += entry["mentions"]
        cur["ai_search_volume"] += entry["ai_search_volume"]
        cur["platforms"].update(entry["platforms"])
    return merged


def plain(text: str, limit: int) -> str:
    text = _MD_MARKS.sub(" ", _MD_QUOTE.sub(" ", _MD_LINK.sub(r"\1", text or "")))
    text = _SPACE.sub(" ", text).strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _sources(item: dict) -> list[dict]:
    out = []
    for s in (item.get("sources") or [])[:MAX_SOURCES]:
        url = str(s.get("url") or "")
        if url.startswith(("http://", "https://")):
            domain = domain_of(s.get("domain") or url)
            out.append({"domain": domain, "url": url[:2048], "title": plain(s.get("title") or "", 200)})
    return out


def _named(domain: str, sources: list[dict], answer: str) -> bool:
    return (
        any(s["domain"] == domain or s["domain"].endswith(f".{domain}") for s in sources) or domain in answer
    )


def questions_from(body: dict, *, brand: str, competitors: list[str]) -> list[dict]:
    """One dict per question: platform, text, volume, excerpt, sources, who's named."""
    rows = []
    for item in _result(body).get("items") or []:
        question = plain(item.get("question") or "", QUESTION_CHARS)
        if not question:
            continue
        answer = (item.get("answer") or "").lower()
        sources = _sources(item)
        rows.append(
            {
                "platform": str(item.get("platform") or "")[:20],
                "question": question,
                "ai_search_volume": max(0, int(item.get("ai_search_volume") or 0)),
                "answer_excerpt": plain(item.get("answer") or "", EXCERPT_CHARS),
                "sources": sources,
                # Cited = the brand's own site is one of the answer's sources.
                "brand_cited": _named(brand, sources, ""),
                "competitors_named": [c for c in competitors if _named(c, sources, answer)],
            }
        )
    return rows
