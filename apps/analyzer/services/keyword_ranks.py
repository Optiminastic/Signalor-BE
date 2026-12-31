"""Keyword tracking: where the brand ranks on Google for each keyword the owner saved.

Positions come from Serper (the same source the rank audit uses). Every refresh appends a
`KeywordRank` row per keyword, so the change since the last check is a comparison of the two
newest rows and nothing is overwritten.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from urllib.parse import urlparse

from django.utils import timezone

from apps.analyzer.pipeline.brand_keywords import MAX_KEYWORD_LENGTH
from apps.analyzer.pipeline.rank_tracker import fetch_serper
from apps.organizations.models import BrandKeyword, KeywordRank, Organization

logger = logging.getLogger("apps")

# Keywords one brand can track, and how deep into Google's results each check reads.
MAX_TRACKED = 25
RESULTS_READ = 20
TOP_TEN = 10
REFRESH_COOLDOWN = timedelta(hours=1)

Fetch = Callable[..., list[dict]]


def brand_domain(url: str) -> str:
    """The bare host of a brand URL: no scheme, path or leading www."""
    host = urlparse(url if "//" in url else f"//{url}").netloc.lower()
    return host.removeprefix("www.")


def _is_brand(domain: str, brand: str) -> bool:
    domain = domain.lower().removeprefix("www.")
    return domain == brand or domain.endswith(f".{brand}")


def position_in(rows: list[dict], brand: str) -> dict | None:
    """The best-placed result on the brand's domain (or a subdomain), else None."""
    if not brand:
        return None
    ours = [row for row in rows if _is_brand(row.get("domain", ""), brand)]
    return min(ours, key=lambda row: row["position"]) if ours else None


def _check(keyword: BrandKeyword, brand: str, fetch: Fetch) -> None:
    try:
        rows = fetch(keyword.keyword, num=RESULTS_READ)
    except Exception as exc:  # a failed lookup must not look like "not ranking"
        logger.warning("keyword rank lookup failed for %s: %s", keyword.pk, exc)
        return
    hit = position_in(rows, brand)
    KeywordRank.objects.create(
        keyword=keyword,
        position=hit["position"] if hit else None,
        url=(hit or {}).get("url", ""),
        title=(hit or {}).get("title", "")[:300],
    )


def refresh_keywords(org: Organization, fetch: Fetch | None = None) -> None:
    """Check every saved keyword once and record the result."""
    lookup = fetch or fetch_serper
    brand = brand_domain(org.url)
    for keyword in org.keywords.all():
        _check(keyword, brand, lookup)


def needs_refresh(org: Organization) -> bool:
    """True when any keyword has never been checked or was last checked over an hour ago."""
    cutoff = timezone.now() - REFRESH_COOLDOWN
    for keyword in org.keywords.prefetch_related("ranks"):
        latest = next(iter(keyword.ranks.all()), None)
        if latest is None or latest.checked_at < cutoff:
            return True
    return False


def add_keyword(org: Organization, raw: str) -> str | None:
    """Save a keyword for tracking; None when it is blank or the limit is reached."""
    keyword = " ".join(str(raw).lower().split())[:MAX_KEYWORD_LENGTH]
    if not keyword or org.keywords.count() >= MAX_TRACKED:
        return None
    org.keywords.get_or_create(keyword=keyword)
    return keyword


def _change(latest: KeywordRank | None, previous: KeywordRank | None) -> int | None:
    """Places gained since the last check (positive = moved up), or None when unknown."""
    if latest is None or previous is None or latest.position is None or previous.position is None:
        return None
    return previous.position - latest.position


def keyword_rows(org: Organization) -> list[dict]:
    rows = []
    for keyword in org.keywords.prefetch_related("ranks"):
        latest, previous = (list(keyword.ranks.all()[:2]) + [None, None])[:2]
        rows.append(
            {
                "keyword": keyword.keyword,
                "position": latest.position if latest else None,
                "previous_position": previous.position if previous else None,
                "change": _change(latest, previous),
                "url": latest.url if latest else "",
                "title": latest.title if latest else "",
                "checked_at": latest.checked_at if latest else None,
            }
        )
    return rows


def summarize(rows: list[dict]) -> dict[str, int]:
    changes = [row["change"] for row in rows if row["change"] is not None]
    return {
        "tracked": len(rows),
        "top10": sum(1 for row in rows if row["position"] is not None and row["position"] <= TOP_TEN),
        "improved": sum(1 for change in changes if change > 0),
        "declined": sum(1 for change in changes if change < 0),
    }
