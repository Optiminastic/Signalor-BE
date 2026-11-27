"""Visits per action from the tracker, for the ledger.

Raw visits are kept 90 days; older days come from the daily totals. Returns None
when the brand has no tracker sending events, so the ledger shows "not measured"
instead of zero.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db.models import Count, Q, Sum

from apps.signals.models import TrackedDaily, TrackedVisit, TrackerSite

RAW_RETENTION = timedelta(days=90)


@dataclass
class ActionTraffic:
    visits: int = 0
    tagged_visits: int = 0


def _raw(site: TrackerSite, since: datetime) -> dict[str, ActionTraffic]:
    rows = (
        TrackedVisit.objects.filter(site=site, started_at__gte=since)
        .exclude(action_id="")
        .values("action_id")
        .annotate(n=Count("id"), tagged=Count("id", filter=Q(tagged=True)))
    )
    return {r["action_id"]: ActionTraffic(r["n"], r["tagged"]) for r in rows}


def _older(site: TrackerSite, since: datetime, until: datetime) -> dict[str, ActionTraffic]:
    rows = (
        TrackedDaily.objects.filter(site=site, day__gte=since.date(), day__lt=until.date())
        .exclude(action_id="")
        .values("action_id")
        .annotate(n=Sum("visits"), tagged=Sum("tagged_visits"))
    )
    return {r["action_id"]: ActionTraffic(r["n"] or 0, r["tagged"] or 0) for r in rows}


def traffic_by_action(org, since: datetime, now: datetime) -> dict[str, ActionTraffic] | None:
    """Action id -> its visits since ``since``; None when no tracker is sending events."""
    site = TrackerSite.objects.filter(organization=org, is_active=True, first_event_at__isnull=False).first()
    if site is None:
        return None
    raw_since = max(since, now - RAW_RETENTION)
    totals = _raw(site, raw_since)
    if since < raw_since:
        for action_id, old in _older(site, since, raw_since).items():
            t = totals.setdefault(action_id, ActionTraffic())
            t.visits += old.visits
            t.tagged_visits += old.tagged_visits
    return totals
