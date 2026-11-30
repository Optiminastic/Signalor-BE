"""Shopping > Insights: what visits from AI answers and Signalor's backlinks turned
into - carts, checkouts, orders and revenue (Signals epic, Feature 6).

Raw visits only (kept 90 days), so the window is at most 90 days. Returns None
when the brand has no tracker sending visits, never zeros.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

from django.db.models import Count, Q

from apps.signals.models import TrackedConversion, TrackedVisit, TrackerSite

from .traffic import conversion_counts

MAX_DAYS = 90
DEFAULT_DAYS = 30
TOP_ACTIONS = 5
_FUNNEL = (("cart", "Add to cart"), ("checkout", "Checkout"), ("purchase", "Order"))


def clamp_sales_days(raw) -> int:
    try:
        days = int(raw)
    except (TypeError, ValueError):
        return DEFAULT_DAYS
    return max(1, min(MAX_DAYS, days))


def _money(value) -> float:
    return float(round(value or Decimal(0), 2))


def _rate(part: int, whole: int) -> float | None:
    return round(part / whole * 100, 1) if whole else None


def _funnel(site: TrackerSite, visits, conversions) -> list[dict]:
    """Visits, then how many of those visits reached each step (distinct visits)."""
    total = visits.count()
    steps = [{"step": "Visits", "visits": total}]
    for kind, label in _FUNNEL:
        steps.append(
            {"step": label, "visits": conversions.filter(kind=kind).values("visit").distinct().count()}
        )
    for prev, step in zip(steps, steps[1:], strict=False):
        step["rate"] = _rate(step["visits"], prev["visits"])
    return steps


def _by_source(site: TrackerSite, visits, conversions) -> list[dict]:
    """Visits, orders and revenue per source: each AI engine, backlink site, search, etc."""
    rows: dict[tuple[str, str], dict] = {}
    for r in visits.values("source", "source_detail").annotate(n=Count("id")):
        rows[(r["source"], r["source_detail"])] = {
            "source": r["source"],
            "detail": r["source_detail"],
            "visits": r["n"],
            "orders": 0,
            "revenue": 0.0,
        }
    sold = conversions.values("visit__source", "visit__source_detail").annotate(**conversion_counts(site))
    for c in sold:
        row = rows.get((c["visit__source"], c["visit__source_detail"]))
        if row:
            row["orders"], row["revenue"] = c["orders"], _money(c["revenue"])
    return sorted(rows.values(), key=lambda r: (-r["revenue"], -r["visits"]))


def _top_actions(site: TrackerSite, conversions, titles: dict[str, str]) -> list[dict]:
    sold = (
        conversions.exclude(visit__action_id="")
        .values("visit__action_id")
        .annotate(**conversion_counts(site))
        .filter(orders__gt=0)
    )
    ranked = sorted(sold, key=lambda c: -(c["revenue"] or 0))[:TOP_ACTIONS]
    return [
        {
            "action_id": c["visit__action_id"],
            "title": titles.get(c["visit__action_id"], "Signalor action"),
            "orders": c["orders"],
            "revenue": _money(c["revenue"]),
        }
        for c in ranked
    ]


def sales_summary(org, days: int, now: datetime, titles: dict[str, str]) -> dict | None:
    """Commerce from tracked visits in the last ``days``; None without a live tracker.
    ``titles`` names actions by their ledger id, for the top-actions list."""
    site = TrackerSite.objects.filter(organization=org, is_active=True, first_event_at__isnull=False).first()
    if site is None:
        return None
    since = now - timedelta(days=days)
    visits = TrackedVisit.objects.filter(site=site, started_at__gte=since)
    conversions = TrackedConversion.objects.filter(site=site, visit__started_at__gte=since)
    agg = conversions.aggregate(**conversion_counts(site))
    verified = conversions.filter(verified=True).aggregate(**conversion_counts(site))
    total_visits = visits.count()
    return {
        "currency": site.currency,
        "days": days,
        "totals": {
            "visits": total_visits,
            "carts": agg["carts"],
            "checkouts": agg["checkouts"],
            "orders": agg["orders"],
            "revenue": _money(agg["revenue"]),
            "conversion_rate": _rate(agg["orders"], total_visits),
            # Orders the store's own server reported; the rest came from browsers.
            "verified_orders": verified["orders"],
            "verified_revenue": _money(verified["revenue"]),
        },
        "funnel": _funnel(site, visits, conversions),
        "by_source": _by_source(site, visits, conversions),
        "top_actions": _top_actions(site, conversions, titles),
        # Orders in other currencies are counted but not added to revenue.
        "other_currency_orders": conversions.filter(kind="purchase")
        .exclude(Q(currency__in=[site.currency, ""]))
        .count(),
    }
