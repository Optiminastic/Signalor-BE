"""
Gathers each source's facts, runs the detectors and syncs the Calendar's to-dos.

- ``after_site_check``: from the daily site check (worker; reads the sitemap).
- ``from_stored``: from stored data only (indexing report, waiting tasks); run every tick.

Neither raises: a failure here must never break the check or the tick that called it.
"""

from __future__ import annotations

import logging
from collections import Counter
from collections.abc import Callable
from urllib.parse import urljoin

import requests
from django.conf import settings

from apps.analyzer.url_guard import SSRFValidationError, guarded_session
from apps.integrations.models import GSCDataSnapshot, Integration

from ...models import GrowthProgram, GrowthTask
from ..indexing import report as indexing_report
from ..indexing.sitemap import fetch_entries
from ..planning.plan import active_cycle
from . import detect
from .sync import SyncResult, sync

logger = logging.getLogger("apps")
MAX_KNOWN_PAGES = 500
TIMEOUT_SECONDS = 10


def _traffic_pages(program: GrowthProgram) -> list[str]:
    """Pages Google sends clicks to, from the stored Search Console snapshot."""
    gsc = Integration.objects.filter(
        organization=program.organization, provider=Integration.Provider.GOOGLE_SEARCH_CONSOLE, is_active=True
    ).first()
    snapshot = (
        GSCDataSnapshot.objects.filter(integration=gsc, sync_status="complete").first() if gsc else None
    )
    pages = snapshot.top_pages if snapshot else []
    return [str(p.get("page", "")) for p in pages if isinstance(p, dict)]


def _live_checker() -> Callable[[str], bool]:
    """True for a URL that answers 200 with HTML at that same address: a redirect, an
    error page or a file is not a page the sitemap is missing."""
    session = guarded_session()

    def is_live(url: str) -> bool:
        try:
            reply = session.get(url, timeout=TIMEOUT_SECONDS, allow_redirects=False, stream=True)
            html = "html" in reply.headers.get("Content-Type", "").lower()
            reply.close()
            return reply.status_code == 200 and html
        except (SSRFValidationError, requests.RequestException):
            return False

    return is_live


def _site(program: GrowthProgram, state: dict, links: list[str]) -> SyncResult:
    url = program.organization.url
    if state.get("down"):
        # While the site is down nothing else can be checked: leave the other to-dos as they are.
        return sync(program, (detect.SITE_DOWN,), detect.site_findings(state))
    evaluated, findings = list(detect.SITE_KINDS), detect.site_findings(state)
    entries = [] if state.get("sitemap_missing") else fetch_entries(url)
    if entries:  # an unreadable sitemap is "unknown", never "no pages missing"
        known = [urljoin(url, link) for link in links] + _traffic_pages(program)
        evaluated += detect.SITEMAP_KINDS
        listed = [e.url for e in entries]
        findings += detect.sitemap_findings(url, listed, known[:MAX_KNOWN_PAGES], _live_checker())
    return sync(program, evaluated, findings)


def after_site_check(program: GrowthProgram, state: dict, links: list[str]) -> SyncResult | None:
    if not settings.GROWTH_FINDINGS_ENABLED:
        return None
    try:
        return _site(program, state, links)
    except Exception:  # noqa: BLE001 - findings must never break the site check
        logger.exception("findings: site sync failed for program %s", program.pk)
        return None


def _waiting(program: GrowthProgram) -> dict[str, int]:
    cycle = active_cycle(program)
    if cycle is None:
        return {}
    rows = cycle.tasks.filter(status=GrowthTask.Status.PLANNED, result_payload__has_key="waiting_for")
    return dict(Counter(str(t.result_payload["waiting_for"]) for t in rows))


def _stored(program: GrowthProgram) -> None:
    report = indexing_report.build(program.organization)
    if report["checked_at"] is not None:  # no completed check: indexing is unknown, not fine
        sync(program, detect.INDEXING_KINDS, detect.indexing_findings(report))
    sync(program, detect.SETUP_KINDS, detect.setup_findings(_waiting(program)))


def from_stored(program: GrowthProgram) -> None:
    if not settings.GROWTH_FINDINGS_ENABLED:
        return
    try:
        _stored(program)
    except Exception:  # noqa: BLE001 - findings must never break the brand's tick
        logger.exception("findings: stored sync failed for program %s", program.pk)
