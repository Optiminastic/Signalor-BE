"""One domain's DataForSEO rank, kept in the same 30-day snapshots as the Citation Authority panel."""

from __future__ import annotations

import logging

import requests
from django.utils import timezone

from apps.integrations.services.dataforseo import (
    DataForSEOError,
    DataForSEONotConfigured,
    fetch_domain_metrics,
)

from ..models import BacklinkSnapshot
from .backlink_authority import SNAPSHOT_TTL

logger = logging.getLogger("apps")


def domain_rank(domain: str) -> int | None:
    """One domain's rank (0-1000), kept 30 days like the panel's. None when it can't be read."""
    snapshot = BacklinkSnapshot.objects.filter(domain=domain).first()
    if snapshot and snapshot.fetched_at >= timezone.now() - SNAPSHOT_TTL:
        return snapshot.rank
    try:
        found = fetch_domain_metrics([domain]).get(domain)
    except (DataForSEONotConfigured, DataForSEOError, requests.RequestException) as exc:
        logger.info("Domain rank lookup failed for %s: %s", domain, exc)
        return None
    if not found:
        return None
    BacklinkSnapshot.objects.update_or_create(
        domain=domain, defaults={k: found[k] for k in ("referring_domains", "backlinks", "rank")}
    )
    return found["rank"]
