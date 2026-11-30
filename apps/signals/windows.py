"""Before vs after for one action (Signals epic, Feature 7): daily signals for the
action's page (or site, for site-wide work), compared as daily averages.

- "Before" is the 30 days before the action went live.
- Each window (7 / 14 / 30 / 90 days) starts when it went live, and is null until it
  has fully passed.
- A signal the brand doesn't measure (no tracker, no crawler data) is null throughout,
  never zero.

Three queries per action, so this runs when one action's drawer opens, not for all.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from datetime import date, datetime, timedelta
from urllib.parse import urlparse

from django.db.models import Count
from django.db.models.functions import TruncDate

from apps.analyzer.models import CrawlerHit, PromptCitation
from apps.signals.models import TrackedVisit, TrackerSite

from .ledger.citations import page_key
from .ledger.types import BACKLINK_KINDS, LedgerAction, host_of

WINDOWS = (7, 14, 30, 90)
BASELINE_DAYS = 30
Daily = dict[date, int]


def _by_day(qs, field: str) -> Daily:
    rows = qs.annotate(day=TruncDate(field)).values("day").annotate(n=Count("id"))
    return {r["day"]: r["n"] for r in rows}


def _site_path(action: LedgerAction) -> str | None:
    """The brand page an action is about, or None for site-wide work (the home page)."""
    path = urlparse(action.target_url or "").path.rstrip("/")
    return path or None


def _crawls(org, action: LedgerAction, since: datetime) -> Daily | None:
    hits = CrawlerHit.objects.filter(organization=org)
    if not hits.exists():
        return None  # no crawler telemetry installed: unknown, not zero
    path = _site_path(action)
    return _by_day(hits.filter(hit_at__gte=since, **({"path": path} if path else {})), "hit_at")


def _citations(org, action: LedgerAction, since: datetime) -> Daily:
    """Citations of the backlink's article, or of the brand's page / site."""
    rows = PromptCitation.objects.filter(
        prompt_result__prompt_track__analysis_run__organization=org,
        prompt_result__prompt_track__deleted_at__isnull=True,
        prompt_result__checked_at__gte=since,
    )
    if action.kind in BACKLINK_KINDS:
        target = page_key(action.evidence_url)
        host = host_of(action.evidence_url)
        rows = rows.filter(domain__in=[host, f"www.{host}"])
    else:
        target = page_key(action.target_url) if _site_path(action) else ""
        rows = rows.filter(is_brand=True)
    days: Counter[date] = Counter()
    for url, at in rows.values_list("url", "prompt_result__checked_at"):
        if not target or page_key(url) == target:
            days[at.date()] += 1
    return dict(days)


def _visits(org, action: LedgerAction, since: datetime) -> Daily | None:
    site = TrackerSite.objects.filter(organization=org, first_event_at__isnull=False).first()
    if site is None:
        return None
    visits = TrackedVisit.objects.filter(site=site, started_at__gte=since)
    if action.kind in BACKLINK_KINDS:
        return _by_day(visits.filter(action_id=action.id), "started_at")
    path = _site_path(action)
    return _by_day(visits.filter(source="ai", **({"landing_path": path} if path else {})), "started_at")


def _average(daily: Daily, start: date, days: int) -> float:
    total = sum(daily.get(start + timedelta(days=i), 0) for i in range(days))
    return round(total / days, 1)


def _row(signal: str, daily: Daily | None, live: date, today: date) -> dict:
    """One signal's daily average before, and in each window that has fully passed."""
    if daily is None:
        return {"signal": signal, "baseline": None, "after": {str(w): None for w in WINDOWS}}
    after = {
        str(w): (_average(daily, live, w) if live + timedelta(days=w) <= today else None) for w in WINDOWS
    }
    return {
        "signal": signal,
        "baseline": _average(daily, live - timedelta(days=BASELINE_DAYS), BASELINE_DAYS),
        "after": after,
    }


def _signals(action: LedgerAction) -> list[tuple[str, Callable]]:
    if action.kind in BACKLINK_KINDS:
        return [
            ("Visits through this link / day", _visits),
            ("AI citations of the article / day", _citations),
        ]
    where = "this page" if _site_path(action) else "your site"
    return [
        (f"AI crawler requests to {where} / day", _crawls),
        (f"AI citations of {where} / day", _citations),
        (f"AI-referred visits to {where} / day", _visits),
    ]


def window_rows(org, action: LedgerAction, now: datetime) -> list[dict]:
    """Before-vs-after rows for an action; empty while it isn't live."""
    if action.live_at is None:
        return []
    live = action.live_at.date()
    since = action.live_at - timedelta(days=BASELINE_DAYS)
    return [_row(label, fetch(org, action, since), live, now.date()) for label, fetch in _signals(action)]
