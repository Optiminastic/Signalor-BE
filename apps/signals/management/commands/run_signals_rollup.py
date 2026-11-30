"""Rebuild the tracker's daily totals and expire old raw visits.

    python manage.py run_signals_rollup [--days 2]

Run hourly (cron or the scheduler). Idempotent: each site-day is rebuilt from its
visits inside one transaction, so a rerun or an overlap gives the same totals. Raw
visits (and their pageviews) older than 90 days are deleted afterwards; the daily
totals are kept.
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta

from django.core.management.base import BaseCommand
from django.db import transaction
from django.db.models import Count, Q, Sum
from django.utils import timezone

from apps.signals.models import TrackedConversion, TrackedDaily, TrackedVisit, TrackerSite
from apps.signals.traffic import RAW_RETENTION, conversion_counts


def rebuild_day(site: TrackerSite, day: date) -> int:
    """Replace one site-day's totals with a fresh count; returns the rows written."""
    start = timezone.make_aware(datetime.combine(day, time.min))
    rows = (
        TrackedVisit.objects.filter(
            site=site, started_at__gte=start, started_at__lt=start + timedelta(days=1)
        )
        .values("source", "action_id")
        .annotate(
            visits=Count("id"),
            tagged=Count("id", filter=Q(tagged=True)),
            pageviews=Sum("pageviews"),
            engaged=Sum("engaged_seconds"),
        )
    )
    sold = {
        (c["visit__source"], c["visit__action_id"]): c
        for c in TrackedConversion.objects.filter(
            site=site, visit__started_at__gte=start, visit__started_at__lt=start + timedelta(days=1)
        )
        .values("visit__source", "visit__action_id")
        .annotate(**conversion_counts(site))
    }
    daily = [
        TrackedDaily(
            site=site,
            day=day,
            source=r["source"],
            action_id=r["action_id"],
            visits=r["visits"],
            tagged_visits=r["tagged"],
            pageviews=r["pageviews"] or 0,
            engaged_seconds=r["engaged"] or 0,
            **_commerce(sold.get((r["source"], r["action_id"]))),
        )
        for r in rows
    ]
    with transaction.atomic():
        TrackedDaily.objects.filter(site=site, day=day).delete()
        TrackedDaily.objects.bulk_create(daily)
    return len(daily)


def _commerce(c: dict | None) -> dict:
    if not c:
        return {}
    return {
        "carts": c["carts"],
        "checkouts": c["checkouts"],
        "orders": c["orders"],
        "revenue": c["revenue"] or 0,
    }


def expire_raw(now: datetime) -> int:
    """Delete raw visits past retention (pageviews go with them); returns visits deleted."""
    deleted, by_model = TrackedVisit.objects.filter(started_at__lt=now - RAW_RETENTION).delete()
    return by_model.get("signals.TrackedVisit", 0)


class Command(BaseCommand):
    help = "Rebuild Signals tracker daily totals and expire raw visits older than 90 days."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days", type=int, default=2, help="How many recent days to rebuild (default 2)."
        )

    def handle(self, *args, days: int, **options):
        now = timezone.now()
        today = now.date()
        written = 0
        for site in TrackerSite.objects.filter(first_event_at__isnull=False):
            for offset in range(max(1, days)):
                written += rebuild_day(site, today - timedelta(days=offset))
        expired = expire_raw(now)
        self.stdout.write(f"signals rollup: {written} daily rows written, {expired} old visits expired")
