"""Read DataForSEO review payloads into plain dicts. Pure.

Field names checked against the sandbox (2026-11-30). Review text is third-party
content: stored and shown as plain text only."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from django.utils.dateparse import parse_datetime

from apps.signals.dfs_tasks import first_result
from apps.signals.mentions.market import domain_of
from apps.signals.mentions.parse import plain

TEXT_CHARS = 1000
REPLY_CHARS = 300
TOP_HIGHLIGHTS = 6


@dataclass
class Listing:
    cid: str
    name: str
    url: str


def match_listing(body: dict, domain: str) -> Listing | None:
    """The Google Business listing whose website is the brand's domain; never a guess."""
    for item in first_result(body).get("items") or []:
        shop = domain_of(item.get("domain") or item.get("url") or "")
        if item.get("cid") and domain and (shop == domain or shop.endswith(f".{domain}")):
            return Listing(
                str(item["cid"]), plain(item.get("title") or "", 255), str(item.get("url") or "")[:2048]
            )
    return None


@dataclass
class Fetched:
    rating: float | None = None
    total_reviews: int | None = None
    reviews: list[dict] = field(default_factory=list)
    highlights: list[dict] = field(default_factory=list)


def _stars(item: dict) -> int | None:
    value = (item.get("rating") or {}).get("value")
    return max(1, min(5, round(float(value)))) if value is not None else None


def _review(item: dict, *, title: str, text: str, author: str, reply: str) -> dict:
    url = str(item.get("review_url") or item.get("url") or "")
    return {
        "review_id": str(item.get("review_id") or url)[:255],
        "rating": _stars(item),
        "title": plain(title, 300),
        "text": plain(text, TEXT_CHARS),
        "author": plain(author, 120),
        "posted_at": parse_datetime(str(item.get("timestamp") or "")) if item.get("timestamp") else None,
        "replied": bool(reply.strip()),
        "reply_excerpt": plain(reply, REPLY_CHARS),
        "url": url[:2048] if url.startswith(("http://", "https://")) else "",
        "verified": item.get("verified"),
    }


def _highlights(items: list[dict]) -> list[dict]:
    counts = Counter(
        (str(h.get("feature") or ""), str(h.get("assessment") or ""))
        for i in items
        for h in i.get("review_highlights") or []
        if h.get("feature")
    )
    return [{"feature": f, "assessment": a, "count": n} for (f, a), n in counts.most_common(TOP_HIGHLIGHTS)]


def read_google(body: dict) -> Fetched:
    result = first_result(body)
    items = result.get("items") or []
    rating = result.get("rating") or {}
    reviews = [
        _review(
            i,
            title="",
            text=i.get("review_text") or i.get("original_review_text") or "",
            author=i.get("profile_name") or "",
            reply=i.get("owner_answer") or "",
        )
        for i in items
    ]
    total = (
        result.get("reviews_count") if result.get("reviews_count") is not None else rating.get("votes_count")
    )
    return Fetched(rating.get("value"), total, reviews, _highlights(items))


def read_trustpilot(body: dict) -> Fetched:
    result = first_result(body)
    items = result.get("items") or []
    rating = result.get("rating") or {}
    reviews = [
        _review(
            i,
            title=i.get("title") or "",
            text=i.get("review_text") or "",
            author=(i.get("user_profile") or {}).get("name") or "",
            reply=" ".join(str(r.get("text") or "") for r in i.get("responses") or []),
        )
        for i in items
    ]
    return Fetched(rating.get("value"), result.get("reviews_count"), reviews, [])
