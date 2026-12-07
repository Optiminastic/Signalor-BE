"""Headline numbers for the console home page."""

from __future__ import annotations

from collections import Counter
from datetime import timedelta

from django.db.models import Count, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.accounts.models import PLAN_LIMITS, Subscription
from apps.accounts.subscription_utils import is_internal_email
from apps.analyzer.models import AnalysisRun

from .users import build_roster

TERMINAL_RUN_STATUSES = {"complete", "failed"}
STUCK_AFTER = timedelta(hours=2)


def _daily_series(rows, days: int, value_key: str) -> list[dict]:
    today = timezone.now().date()
    by_day = {row["day"]: row[value_key] for row in rows}
    series = []
    for offset in range(days - 1, -1, -1):
        day = today - timedelta(days=offset)
        value = by_day.get(day) or 0
        series.append({"date": day.isoformat(), "value": round(float(value), 4)})
    return series


def overview() -> dict:
    now = timezone.now()
    d1, d7, d30 = now - timedelta(days=1), now - timedelta(days=7), now - timedelta(days=30)
    roster = build_roster()
    customers = [r for r in roster if not r.is_internal]

    def _count_since(attr, since):
        return sum(1 for r in customers if getattr(r, attr) and getattr(r, attr) >= since)

    paying_subs = [s for s in Subscription.objects.all() if s.is_active and not is_internal_email(s.email)]
    by_plan = Counter(s.plan for s in paying_subs)
    mrr_gbp = sum(
        float(PLAN_LIMITS.get(s.plan, PLAN_LIMITS["starter"]).get("price_gbp") or 0) for s in paying_subs
    )

    runs_24h = dict(
        AnalysisRun.objects.filter(created_at__gte=d1).values_list("status").annotate(n=Count("id"))
    )
    stuck = (
        AnalysisRun.objects.exclude(status__in=TERMINAL_RUN_STATUSES)
        .filter(created_at__lt=now - STUCK_AFTER, created_at__gte=d7)
        .count()
    )
    spend_30d = AnalysisRun.objects.filter(created_at__gte=d30).aggregate(t=Sum("llm_cost_usd"))["t"] or 0.0

    signups_by_day = Counter(
        r.signed_up_at.date() for r in customers if r.signed_up_at and r.signed_up_at >= d30
    )
    spend_rows = (
        AnalysisRun.objects.filter(created_at__gte=d30)
        .annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(total=Sum("llm_cost_usd"))
    )
    top_spenders = sorted(customers, key=lambda r: r.llm_spend_30d, reverse=True)[:5]

    return {
        "users": {
            "total": len(customers),
            "signups_7d": _count_since("signed_up_at", d7),
            "signups_30d": _count_since("signed_up_at", d30),
            "active_7d": _count_since("last_active_at", d7),
            "active_30d": _count_since("last_active_at", d30),
            "near_limit": sum(1 for r in customers if r.near_limit),
            "with_overrides": sum(1 for r in customers if r.overrides),
        },
        "revenue": {
            "paying_customers": len(paying_subs),
            "by_plan": [
                {"plan": plan, "label": PLAN_LIMITS.get(plan, PLAN_LIMITS["starter"])["label"], "count": n}
                for plan, n in by_plan.most_common()
            ],
            "estimated_mrr_gbp": round(mrr_gbp, 2),
            "new_paid_30d": sum(1 for s in paying_subs if s.created_at >= d30),
            "past_due": Subscription.objects.filter(status__in=["past_due", "unpaid"]).count(),
            "canceled_30d": Subscription.objects.filter(status="canceled", updated_at__gte=d30).count(),
        },
        "runs": {
            "last_24h": sum(runs_24h.values()),
            "failed_24h": runs_24h.get("failed", 0),
            "completed_24h": runs_24h.get("complete", 0),
            "stuck": stuck,
        },
        "llm": {"spend_30d_usd": round(float(spend_30d), 2)},
        "series": {
            "signups_30d": _daily_series(
                [{"day": day, "n": n} for day, n in signups_by_day.items()], 30, "n"
            ),
            "llm_spend_30d": _daily_series(list(spend_rows), 30, "total"),
        },
        "top_spenders": [
            {
                "email": r.email,
                "plan_label": r.plan_label,
                "llm_spend_30d": r.llm_spend_30d,
                "ai_budget_pct": r.ai_budget_pct,
            }
            for r in top_spenders
            if r.llm_spend_30d > 0
        ],
    }
