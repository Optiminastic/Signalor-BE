"""The sites linking to a brand's website (referring domains), from DataForSEO.

Each fetch is two paid DataForSEO calls, so the result is cached per brand for
7 days and a refresh is an explicit action. If DataForSEO fails, the last saved
copy is served (marked ``cached``) rather than an error.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any
from urllib.parse import urlparse

from django.utils import timezone

from apps.analyzer.models import AnalysisRun, ReferringDomainsSnapshot
from apps.integrations.services.dataforseo import (
    DataForSEOError,
    DataForSEONotConfigured,
    fetch_backlink_profile,
)

logger = logging.getLogger("apps")

CACHE_TTL = timedelta(days=7)


class ReferringDomainsError(Exception):
    """No profile could be fetched and none is saved."""


def brand_domain(run: AnalysisRun) -> str:
    url = (run.url or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = f"https://{url}"
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def _serialize(snapshot: ReferringDomainsSnapshot, *, cached: bool) -> dict[str, Any]:
    return {
        "domain": snapshot.domain,
        "summary": snapshot.summary or {},
        "domains": snapshot.domains or [],
        "synced_at": snapshot.synced_at.isoformat() if snapshot.synced_at else None,
        "cached": cached,
    }


def _fresh(snapshot: ReferringDomainsSnapshot, domain: str) -> bool:
    return snapshot.domain == domain and timezone.now() - snapshot.synced_at < CACHE_TTL


def get_or_fetch(run: AnalysisRun, *, force: bool = False) -> dict[str, Any]:
    """The brand's saved profile, or a fresh one when missing, stale, for another
    domain, or ``force`` is set. Raises ReferringDomainsError or
    DataForSEONotConfigured when nothing can be returned."""
    domain = brand_domain(run)
    if not domain:
        raise ReferringDomainsError("This brand has no website address.")
    existing = ReferringDomainsSnapshot.objects.filter(organization=run.organization).first()
    if existing and not force and _fresh(existing, domain):
        return _serialize(existing, cached=True)
    try:
        profile = fetch_backlink_profile(domain)
    except (DataForSEONotConfigured, DataForSEOError) as exc:
        logger.warning("referring_domains fetch failed for org %s: %s", run.organization_id, exc)
        if existing and existing.domain == domain:
            return _serialize(existing, cached=True)
        if isinstance(exc, DataForSEONotConfigured):
            raise
        raise ReferringDomainsError("Backlink data is unavailable right now. Try again later.") from exc
    snapshot, _ = ReferringDomainsSnapshot.objects.update_or_create(
        organization=run.organization,
        defaults={"domain": domain, "summary": profile["summary"], "domains": profile["domains"]},
    )
    return _serialize(snapshot, cached=False)
