"""Nightly business metrics: compute one UTC day and store it in ``DailyMetric``."""

from __future__ import annotations

from collections import Counter
from datetime import UTC, date, datetime, time, timedelta

from django.db.models import Q, Sum
from django.utils import timezone

from apps.accounts.models import PLAN_LIMITS, Subscription
from apps.accounts.subscription_utils import is_internal_email
from apps.analyzer.models import AnalysisRun, AutoFixJob
from apps.organizations.models import Organization

from ..models import DailyMetric
from .money import _paid_invoices, _signal_cost_models, fx_rates, to_gbp
from .users import build_roster


def _bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time.min, tzinfo=UTC)
    return start, start + timedelta(days=1)


def flows(day: date, roster=None) -> dict:
    """Counts and money that happened on ``day``; recomputable from raw tables."""
    start, end = _bounds(day)
    roster = roster if roster is not None else build_roster()
    runs = AnalysisRun.objects.filter(created_at__gte=start, created_at__lt=end)
    signals = 0.0
    for _key, _label, model in _signal_cost_models():
        signals += float(
            model.objects.filter(created_at__gte=start, created_at__lt=end).aggregate(t=Sum("cost_usd"))["t"]
            or 0
        )
    rates = fx_rates()
    revenue = 0.0
    unconverted = 0
    for inv in _paid_invoices(start, end).only("email", "amount", "currency"):
        if is_internal_email(inv.email):
            continue
        gbp = to_gbp(inv.amount, inv.currency, rates)
        if gbp is None:
            unconverted += 1
        else:
            revenue += gbp
    customer_subs = Subscription.objects.exclude(status="unpaid")
    return {
        "signups": sum(
            1 for r in roster if not r.is_internal and r.signed_up_at and start <= r.signed_up_at < end
        ),
        "new_brands": Organization.objects.filter(created_at__gte=start, created_at__lt=end).count(),
        "analyses": runs.count(),
        "analyses_failed": runs.filter(status="failed").count(),
        "autofixes": AutoFixJob.objects.filter(created_at__gte=start, created_at__lt=end).count(),
        "new_paid": sum(
            1
            for s in customer_subs.filter(created_at__gte=start, created_at__lt=end)
            if not is_internal_email(s.email)
        ),
        "cancellations": sum(
            1
            for s in Subscription.objects.filter(
                Q(deactivated_at__gte=start, deactivated_at__lt=end)
                | Q(deactivated_at__isnull=True, status="canceled", updated_at__gte=start, updated_at__lt=end)
            )
            if not is_internal_email(s.email)
        ),
        "llm_cost_usd": round(float(runs.aggregate(t=Sum("llm_cost_usd"))["t"] or 0.0), 4),
        "signals_cost_usd": round(signals, 4),
        "revenue_gbp": round(revenue, 2),
        "revenue_unconverted": unconverted,
    }


def point_in_time(roster=None) -> dict:
    """Values that only exist "now": read them on the night, never backfill."""
    now = timezone.now()
    roster = roster if roster is not None else build_roster()
    customers = [r for r in roster if not r.is_internal]
    paying = [s for s in Subscription.objects.all() if s.is_active and not is_internal_email(s.email)]
    return {
        "total_customers": len(customers),
        "paying_customers": len(paying),
        "active_7d": sum(
            1 for r in customers if r.last_active_at and r.last_active_at >= now - timedelta(days=7)
        ),
        "past_due": sum(
            1
            for s in Subscription.objects.filter(status__in=["past_due", "unpaid"]).exclude(
                payment_subscription_id=""
            )
            if not is_internal_email(s.email)
        ),
        "estimated_mrr_gbp": round(
            sum(float(PLAN_LIMITS.get(s.plan, PLAN_LIMITS["starter"]).get("price_gbp") or 0) for s in paying),
            2,
        ),
        "paying_by_plan": dict(Counter(s.plan for s in paying)),
    }


def snapshot(day: date, *, with_point_in_time: bool) -> DailyMetric:
    """Upsert the row for ``day``. Safe to re-run; flows are overwritten."""
    roster = build_roster()
    values = flows(day, roster)
    if with_point_in_time:
        values.update(point_in_time(roster))
    row, _ = DailyMetric.objects.update_or_create(date=day, defaults=values)
    return row


METRIC_FIELDS = (
    "signups",
    "new_brands",
    "analyses",
    "analyses_failed",
    "autofixes",
    "new_paid",
    "cancellations",
    "llm_cost_usd",
    "signals_cost_usd",
    "revenue_gbp",
    "revenue_unconverted",
    "total_customers",
    "paying_customers",
    "active_7d",
    "past_due",
    "estimated_mrr_gbp",
    "paying_by_plan",
)


def recent(days: int = 90) -> dict:
    since = timezone.now().date() - timedelta(days=days)
    rows = list(DailyMetric.objects.filter(date__gte=since).order_by("date"))
    latest = rows[-1].computed_at if rows else None
    return {
        "days": days,
        "last_computed_at": latest,
        "rows": [{"date": r.date.isoformat(), **{f: getattr(r, f) for f in METRIC_FIELDS}} for r in rows],
    }
