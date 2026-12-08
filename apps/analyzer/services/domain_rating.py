"""
Free Domain Rating tool service.

Public, no-auth domain authority lookup powering ``/api/analyzer/tools/domain-rating/``.
For any domain a visitor enters, return a 0-100 Domain Rating.

Sources, cheapest first:
  1. ``BacklinkSnapshot`` — DataForSEO metrics already fetched this week (by a
     customer report or the admin console's backlink refresh). Free.
  2. DataForSEO (paid) — bulk rank (0-1000, shown as 0-100) and referring domains.
     The result is saved as a snapshot, so the next visitor gets it free. Paid
     lookups are capped per day across all visitors (FREE_DOMAIN_RATING_DAILY_LOOKUPS).
  3. Open PageRank (free tier) — only when DataForSEO isn't configured.

Results are also cached per domain for 7 days.
"""
from __future__ import annotations

import logging
import re
from datetime import timedelta

from django.conf import settings
from django.core.cache import cache
from django.utils import timezone

from core.cache.keys import cached_or_compute

logger = logging.getLogger("apps")

# Open PageRank scores are 0-10; DataForSEO ranks are 0-1000. Both shown as 0-100.
PAGERANK_TO_DR = 10
CACHE_TTL_SECONDS = 60 * 60 * 24 * 7
SNAPSHOT_MAX_AGE = timedelta(days=7)

# Hostname validation: 1+ labels, a TLD of 2+ letters, no scheme/path/spaces.
_DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,}$"
)


class InvalidDomain(ValueError):
    """Raised when the supplied domain is empty or malformed — view returns 400."""


class LookupBudgetExhausted(RuntimeError):
    """Today's paid lookups for the free tool are used up — view returns 503."""


def normalize_domain(domain: str) -> str:
    """Strip scheme, www., and any path/query so we're left with a bare host."""
    d = (domain or "").strip().lower()
    for prefix in ("https://", "http://"):
        if d.startswith(prefix):
            d = d[len(prefix) :]
    if d.startswith("www."):
        d = d[4:]
    return d.rstrip("/").split("/")[0].split("?")[0].split("#")[0]


# Back-compat alias for existing callers within this module.
_normalize = normalize_domain


def is_valid_domain(domain: str) -> bool:
    """True when ``domain`` is a well-formed bare hostname (post-normalize)."""
    return bool(domain and _DOMAIN_RE.match(domain))


def _dr(page_rank_decimal: float | None) -> int:
    """Scale a 0-10 Open PageRank score to a 0-100 rating, clamped."""
    value = round((page_rank_decimal or 0) * PAGERANK_TO_DR)
    return max(0, min(100, value))


def rank_to_rating(rank: int | None) -> int:
    """Scale a 0-1000 DataForSEO rank to a 0-100 rating, clamped."""
    return max(0, min(100, round((rank or 0) / 10)))


def get_or_generate(domain: str) -> dict:
    """
    Validate ``domain`` and return its Domain Rating payload (cached 7d).

    Raises ``InvalidDomain`` for a malformed hostname and ``LookupBudgetExhausted``
    when today's paid lookups are used up. DataForSEO / Open PageRank errors
    propagate so the view can map them to 502 / 503.
    """
    target = _normalize(domain)
    if not target or not _DOMAIN_RE.match(target):
        raise InvalidDomain("Enter a valid domain, e.g. signalor.ai")

    return cached_or_compute(
        f"domain-rating:v2:{target}",
        CACHE_TTL_SECONDS,
        lambda: _build(target),
    )


def _payload(target: str, *, rank: int, referring_domains: int, backlinks: int, fetched_at) -> dict:
    return {
        "domain": target,
        "domain_rating": rank_to_rating(rank),
        "referring_domains": referring_domains,
        "backlinks": backlinks,
        "global_rank": None,
        "found": bool(rank or referring_domains),
        "source": "dataforseo",
        "fetched_at": fetched_at.isoformat(),
    }


def _dataforseo_configured() -> bool:
    return bool(getattr(settings, "DATAFORSEO_LOGIN", "") and getattr(settings, "DATAFORSEO_PASSWORD", ""))


def _take_budget() -> None:
    """Count one paid lookup against today's ceiling; raise when it's used up."""
    limit = int(getattr(settings, "FREE_DOMAIN_RATING_DAILY_LOOKUPS", 300))
    key = f"domain-rating:budget:{timezone.now():%Y-%m-%d}"
    try:
        cache.add(key, 0, 60 * 60 * 26)
        used = cache.incr(key)
    except Exception:  # cache down: fail closed, this route spends money
        logger.warning("domain_rating: budget counter unavailable", exc_info=True)
        raise LookupBudgetExhausted("Lookup budget unavailable.") from None
    if used > limit:
        raise LookupBudgetExhausted("Daily lookups used up.")


def _build(target: str) -> dict:
    from apps.analyzer.models import BacklinkSnapshot

    snap = BacklinkSnapshot.objects.filter(
        domain=target, fetched_at__gte=timezone.now() - SNAPSHOT_MAX_AGE
    ).first()
    if snap:
        return _payload(
            target,
            rank=snap.rank,
            referring_domains=snap.referring_domains,
            backlinks=snap.backlinks,
            fetched_at=snap.fetched_at,
        )

    if _dataforseo_configured():
        from apps.integrations.services.dataforseo import fetch_domain_metrics

        _take_budget()
        m = fetch_domain_metrics([target]).get(target) or {"rank": 0, "referring_domains": 0, "backlinks": 0}
        snap, _ = BacklinkSnapshot.objects.update_or_create(
            domain=target,
            defaults={"rank": m["rank"], "referring_domains": m["referring_domains"], "backlinks": m["backlinks"]},
        )
        return _payload(
            target,
            rank=m["rank"],
            referring_domains=m["referring_domains"],
            backlinks=m["backlinks"],
            fetched_at=snap.fetched_at,
        )

    from apps.integrations.services.openpagerank import fetch_page_rank

    pr = fetch_page_rank(target)
    return {
        "domain": target,
        "domain_rating": _dr(pr["page_rank_decimal"]),
        "referring_domains": None,
        "backlinks": None,
        "global_rank": pr["global_rank"],
        "found": pr["found"],
        "source": "openpagerank",
        "fetched_at": timezone.now().isoformat(),
    }
