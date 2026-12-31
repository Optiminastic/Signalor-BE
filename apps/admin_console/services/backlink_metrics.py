"""Backlink strength for every catalog domain, from DataForSEO.

The vendors' own DA/DR are their claims. This fills ``BacklinkSnapshot`` (the
same 30-day cache the customer Citation Authority panel reads) with DataForSEO's
referring domains, total backlinks and rank for each domain the vendors sell,
so staff can judge a domain on independent numbers.

Cost control: only domains with no snapshot, or one older than the TTL, are
sent; the bulk endpoints take up to ``BATCH_SIZE`` targets per call (two calls
per batch: referring domains + rank); one run is capped at ``MAX_PER_RUN``
domains and the rest wait for the next run. A cache lock stops two runs at once.
"""

from __future__ import annotations

import logging
import threading

import requests
from django.conf import settings
from django.core.cache import cache
from django.db import close_old_connections
from django.utils import timezone

from apps.analyzer.models import BacklinkSnapshot
from apps.analyzer.models.backlinks import BacklinkProduct
from apps.analyzer.services.backlink_authority import SNAPSHOT_TTL
from apps.integrations.services.dataforseo import (
    DataForSEOError,
    DataForSEONotConfigured,
    fetch_domain_metrics,
)

logger = logging.getLogger("apps")

BATCH_SIZE = 1000  # DataForSEO's per-task target limit for the bulk backlink endpoints
MAX_PER_RUN = 5000
LOCK_KEY = "admin_console:backlink_metrics:lock"
LOCK_SECONDS = 15 * 60
LAST_RUN_KEY = "admin_console:backlink_metrics:last"
LAST_RUN_SECONDS = 30 * 24 * 3600


class MetricsNotConfigured(RuntimeError):
    """DataForSEO credentials are missing."""


class MetricsBusy(RuntimeError):
    """Another refresh is already running."""


def normalise(domain: str) -> str:
    d = (domain or "").strip().lower()
    return d[4:] if d.startswith("www.") else d


def catalog_domains(vendor: str = "") -> set[str]:
    qs = BacklinkProduct.objects.all()
    if vendor:
        qs = qs.filter(provider__slug=vendor)
    return {d for d in (normalise(x) for x in qs.values_list("domain", flat=True)) if d}


def stale(domains: set[str]) -> list[str]:
    """Domains with no snapshot or an expired one, oldest first."""
    cutoff = timezone.now() - SNAPSHOT_TTL
    fresh = set(
        BacklinkSnapshot.objects.filter(domain__in=domains, fetched_at__gte=cutoff).values_list(
            "domain", flat=True
        )
    )
    return sorted(domains - fresh)


def coverage(vendor: str = "") -> dict:
    domains = catalog_domains(vendor)
    missing = stale(domains)
    return {"domains": len(domains), "fresh": len(domains) - len(missing), "stale": len(missing)}


def is_configured() -> bool:
    return bool(getattr(settings, "DATAFORSEO_LOGIN", "") and getattr(settings, "DATAFORSEO_PASSWORD", ""))


def is_running() -> bool:
    return cache.get(LOCK_KEY) is not None


def last_run() -> dict | None:
    return cache.get(LAST_RUN_KEY)


def _acquire() -> None:
    if not is_configured():
        raise MetricsNotConfigured("DataForSEO credentials are not set on the backend.")
    if not cache.add(LOCK_KEY, 1, LOCK_SECONDS):
        raise MetricsBusy("A backlink data refresh is already running.")


def _run(vendor: str, limit: int, actor: str) -> dict:
    """The work itself. The caller holds the lock; this releases it."""
    try:
        domains = catalog_domains(vendor)
        todo = stale(domains)
        picked = todo[: max(0, limit)]
        saved, calls, error = 0, 0, None
        for start in range(0, len(picked), BATCH_SIZE):
            chunk = picked[start : start + BATCH_SIZE]
            try:
                metrics = fetch_domain_metrics(chunk)
            except DataForSEONotConfigured:
                error = "DataForSEO credentials are not set on the backend."
                break
            except (DataForSEOError, requests.RequestException) as exc:
                logger.warning("admin_console: DataForSEO backlink refresh failed: %s", exc)
                error = (
                    "DataForSEO did not answer. What was fetched before the error is saved; try again later."
                )
                break
            calls += 2
            for domain, m in metrics.items():
                BacklinkSnapshot.objects.update_or_create(
                    domain=domain,
                    defaults={
                        "referring_domains": m["referring_domains"],
                        "backlinks": m["backlinks"],
                        "rank": m["rank"],
                    },
                )
                saved += 1
        result = {
            "vendor": vendor,
            "by": actor,
            "finished_at": timezone.now().isoformat(),
            "domains": len(domains),
            "checked": saved,
            "remaining": len(todo) - saved,
            "already_fresh": len(domains) - len(todo),
            "api_calls": calls,
            "error": error,
        }
        cache.set(LAST_RUN_KEY, result, LAST_RUN_SECONDS)
        logger.info(
            "admin_console: backlink metrics refreshed %s", {k: v for k, v in result.items() if k != "by"}
        )
        return result
    finally:
        cache.delete(LOCK_KEY)


def refresh(*, vendor: str = "", limit: int = MAX_PER_RUN, actor: str = "scheduler") -> dict:
    """Run now, in this process (management command / cron). Returns the counts."""
    _acquire()
    return _run(vendor, limit, actor)


def start_refresh(*, vendor: str = "", actor: str) -> dict:
    """Start a refresh in a background thread and return at once.

    Raises ``MetricsNotConfigured`` or ``MetricsBusy`` before starting, so the
    caller can answer the request honestly.
    """
    _acquire()
    pending = len(stale(catalog_domains(vendor)))

    def work() -> None:
        try:
            _run(vendor, MAX_PER_RUN, actor)
        except Exception:
            logger.exception("admin_console: backlink metrics refresh crashed")
            cache.delete(LOCK_KEY)
        finally:
            close_old_connections()

    threading.Thread(target=work, name="console-backlink-metrics", daemon=True).start()
    return {"started": True, "pending": pending, "will_check": min(pending, MAX_PER_RUN)}
