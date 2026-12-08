"""Revenue, provider cost and margin, in GBP at the console's fixed rates.

Revenue is what Dodo actually collected (``InvoiceRecord``), not list price.
Costs are measured provider charges recorded by the product: LLM spend on
analysis runs (which also absorbs auto-fix, blog and GEO-improvement calls) and
the per-check costs of the signal monitors. Payments in a currency with no
configured rate are counted, never silently converted.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import Decimal

from django.conf import settings
from django.db.models import Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from apps.accounts.models import PLAN_LIMITS, InvoiceRecord, Subscription
from apps.accounts.subscription_utils import is_internal_email
from apps.analyzer.models import AnalysisRun

PAID_STATUSES = ("succeeded", "paid", "active")


def cancelled_at(sub) -> datetime | None:
    """When a subscription ended: ``deactivated_at``, else the last update of a cancelled row."""
    if sub.deactivated_at:
        return sub.deactivated_at
    return sub.updated_at if sub.status == "canceled" else None


def fx_rates() -> dict[str, float]:
    return {
        k.lower(): float(v) for k, v in getattr(settings, "ADMIN_CONSOLE_FX_TO_GBP", {"gbp": 1.0}).items()
    }


def to_gbp(amount: Decimal | float | None, currency: str, rates: dict[str, float]) -> float | None:
    """``None`` when there is no rate for the currency (the caller counts these)."""
    rate = rates.get((currency or "").lower())
    if rate is None or amount is None:
        return None
    return float(amount) * rate


def usd_to_gbp(amount: float, rates: dict[str, float]) -> float:
    return amount * rates.get("usd", 0.79)


def _signal_cost_models():
    from apps.signals.models import AiMentionSnapshot, ReviewRefresh, ShoppingCheck

    return (
        ("ai_mentions", "AI mention checks", AiMentionSnapshot),
        ("shopping", "Shopping checks", ShoppingCheck),
        ("reviews", "Review refreshes", ReviewRefresh),
    )


def _paid_invoices(since: datetime, until: datetime | None = None):
    qs = InvoiceRecord.objects.filter(created_at__gte=since, status__in=PAID_STATUSES)
    if until is not None:
        qs = qs.filter(created_at__lt=until)
    return qs


@dataclass
class _Account:
    email: str
    revenue_gbp: float = 0.0
    llm_usd: float = 0.0
    signals_usd: float = 0.0
    unconverted: int = 0
    plan_label: str = "No plan"
    by_source: dict[str, float] = field(default_factory=dict)


def costs_and_margin(days: int = 30) -> dict:
    """Spend by source and day, revenue, and margin per customer for the window."""
    now = timezone.now()
    since = now - timedelta(days=days)
    rates = fx_rates()

    runs = AnalysisRun.objects.filter(created_at__gte=since)
    llm_total = float(runs.aggregate(t=Sum("llm_cost_usd"))["t"] or 0.0)
    by_day: dict[date, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for row in runs.annotate(day=TruncDate("created_at")).values("day").annotate(t=Sum("llm_cost_usd")):
        by_day[row["day"]]["analysis"] += float(row["t"] or 0.0)

    accounts: dict[str, _Account] = {}

    def acct(email: str) -> _Account:
        key = (email or "").lower()
        if key not in accounts:
            accounts[key] = _Account(email=key)
        return accounts[key]

    for email, total in runs.values_list("email").annotate(t=Sum("llm_cost_usd")):
        if email:
            a = acct(email)
            a.llm_usd += float(total or 0.0)
            a.by_source["analysis"] = a.by_source.get("analysis", 0.0) + float(total or 0.0)

    sources = [
        {
            "key": "analysis",
            "label": "Analyses, fixes and content (LLM)",
            "usd": round(llm_total, 4),
            "in_budget": True,
        }
    ]
    signals_total = 0.0
    for key, label, model in _signal_cost_models():
        qs = model.objects.filter(created_at__gte=since)
        total = float(qs.aggregate(t=Sum("cost_usd"))["t"] or 0)
        signals_total += total
        sources.append({"key": key, "label": label, "usd": round(total, 4), "in_budget": False})
        for row in qs.annotate(day=TruncDate("created_at")).values("day").annotate(t=Sum("cost_usd")):
            by_day[row["day"]][key] += float(row["t"] or 0)
        for email, t in qs.values_list("organization__owner_email").annotate(t=Sum("cost_usd")):
            if email:
                a = acct(email)
                a.signals_usd += float(t or 0)
                a.by_source[key] = a.by_source.get(key, 0.0) + float(t or 0)

    revenue_gbp = 0.0
    unconverted = 0
    for inv in _paid_invoices(since).only("email", "amount", "currency"):
        gbp = to_gbp(inv.amount, inv.currency, rates)
        a = acct(inv.email)
        if gbp is None:
            unconverted += 1
            a.unconverted += 1
            continue
        revenue_gbp += gbp
        a.revenue_gbp += gbp

    subs = {
        s.email.lower(): s
        for s in Subscription.objects.filter(email__in=[a.email for a in accounts.values()])
    }
    rows = []
    for a in accounts.values():
        if is_internal_email(a.email):
            continue
        sub = subs.get(a.email)
        if sub is not None:
            a.plan_label = PLAN_LIMITS.get(sub.plan, PLAN_LIMITS["starter"])["label"]
        cost_gbp = usd_to_gbp(a.llm_usd + a.signals_usd, rates)
        margin = a.revenue_gbp - cost_gbp
        rows.append(
            {
                "email": a.email,
                "plan_label": a.plan_label,
                "revenue_gbp": round(a.revenue_gbp, 2),
                "cost_usd": round(a.llm_usd + a.signals_usd, 4),
                "ai_cost_usd": round(a.llm_usd, 4),  # counts toward the AI budget
                "signals_cost_usd": round(a.signals_usd, 4),  # shown only; not in the budget
                "cost_gbp": round(cost_gbp, 2),
                "margin_gbp": round(margin, 2),
                "margin_pct": round(margin / a.revenue_gbp * 100, 1) if a.revenue_gbp > 0 else None,
                "unconverted_payments": a.unconverted,
            }
        )
    # Worst first: the accounts staff need to look at.
    rows.sort(key=lambda r: (r["margin_gbp"], -r["cost_usd"]))

    internal_usd = sum(a.llm_usd + a.signals_usd for a in accounts.values() if is_internal_email(a.email))
    total_usd = llm_total + signals_total
    cost_gbp = usd_to_gbp(total_usd, rates)
    today = now.date()
    series = []
    for offset in range(days - 1, -1, -1):
        d = today - timedelta(days=offset)
        day = by_day.get(d, {})
        series.append(
            {"date": d.isoformat(), **{s["key"]: round(day.get(s["key"], 0.0), 4) for s in sources}}
        )

    return {
        "days": days,
        "fx": {"usd_to_gbp": rates.get("usd"), "rates": rates},
        "totals": {
            "cost_usd": round(total_usd, 2),
            "cost_gbp": round(cost_gbp, 2),
            "internal_cost_usd": round(internal_usd, 2),
            "revenue_gbp": round(revenue_gbp, 2),
            "margin_gbp": round(revenue_gbp - cost_gbp, 2),
            "margin_pct": round((revenue_gbp - cost_gbp) / revenue_gbp * 100, 1) if revenue_gbp > 0 else None,
            "unconverted_payments": unconverted,
            "outside_budget_usd": round(signals_total, 2),
        },
        "sources": sources,
        "series": series,
        "accounts": rows,
    }


def revenue(months: int = 12) -> dict:
    """Collected revenue per month, subscription movement, and payment problems."""
    now = timezone.now()
    # First day of the month (months - 1) before the current one, by calendar arithmetic.
    index = now.year * 12 + (now.month - 1) - (months - 1)
    start = now.replace(
        year=index // 12, month=index % 12 + 1, day=1, hour=0, minute=0, second=0, microsecond=0
    )
    rates = fx_rates()

    month_rows: dict[str, dict] = {}
    cursor = start
    for _ in range(months):
        key = cursor.strftime("%Y-%m")
        month_rows[key] = {
            "month": key,
            "revenue_gbp": 0.0,
            "payments": 0,
            "unconverted": 0,
            "new_subs": 0,
            "cancelled": 0,
        }
        cursor = (cursor + timedelta(days=32)).replace(day=1)

    by_plan_month: dict[str, float] = defaultdict(float)
    for inv in _paid_invoices(start).only("email", "amount", "currency", "plan", "created_at"):
        if is_internal_email(inv.email):
            continue
        row = month_rows.get(inv.created_at.strftime("%Y-%m"))
        if row is None:
            continue
        gbp = to_gbp(inv.amount, inv.currency, rates)
        row["payments"] += 1
        if gbp is None:
            row["unconverted"] += 1
            continue
        row["revenue_gbp"] += gbp
        if inv.created_at >= now - timedelta(days=30):
            by_plan_month[inv.plan or "unknown"] += gbp

    subs = [s for s in Subscription.objects.all() if not is_internal_email(s.email)]
    for s in subs:
        if s.created_at and s.created_at >= start and s.status != "unpaid":
            row = month_rows.get(s.created_at.strftime("%Y-%m"))
            if row:
                row["new_subs"] += 1
        ended = cancelled_at(s)
        if ended and ended >= start:
            row = month_rows.get(ended.strftime("%Y-%m"))
            if row:
                row["cancelled"] += 1

    for row in month_rows.values():
        row["revenue_gbp"] = round(row["revenue_gbp"], 2)

    active = [s for s in subs if s.is_active]
    plan_counts: dict[str, int] = defaultdict(int)
    for s in active:
        plan_counts[s.plan] += 1
    mrr = sum(float(PLAN_LIMITS.get(s.plan, PLAN_LIMITS["starter"]).get("price_gbp") or 0) for s in active)

    problems = sorted(
        (
            {
                "email": s.email,
                "plan_label": PLAN_LIMITS.get(s.plan, PLAN_LIMITS["starter"])["label"],
                "status": s.status,
                "current_period_end": s.current_period_end,
                "since": s.updated_at,
            }
            for s in subs
            if s.status in ("past_due", "unpaid") and s.payment_subscription_id
        ),
        key=lambda p: p["since"] or now,
    )
    renewals = sorted(
        (
            {
                "email": s.email,
                "plan_label": PLAN_LIMITS.get(s.plan, PLAN_LIMITS["starter"])["label"],
                "current_period_end": s.current_period_end,
                "list_price_gbp": PLAN_LIMITS.get(s.plan, PLAN_LIMITS["starter"]).get("price_gbp"),
            }
            for s in active
            if s.current_period_end and now <= s.current_period_end <= now + timedelta(days=14)
        ),
        key=lambda r: r["current_period_end"],
    )
    last_30 = sum(by_plan_month.values())
    return {
        "months": list(month_rows.values()),
        "collected_30d_gbp": round(last_30, 2),
        "collected_30d_by_plan": [
            {
                "plan": p,
                "label": PLAN_LIMITS.get(p, {}).get("label", p.title() or "Unknown"),
                "gbp": round(v, 2),
            }
            for p, v in sorted(by_plan_month.items(), key=lambda kv: -kv[1])
        ],
        "active": {
            "count": len(active),
            "estimated_mrr_gbp": round(mrr, 2),
            "by_plan": [
                {
                    "plan": p,
                    "label": PLAN_LIMITS.get(p, PLAN_LIMITS["starter"])["label"],
                    "count": n,
                    "list_price_gbp": PLAN_LIMITS.get(p, PLAN_LIMITS["starter"]).get("price_gbp"),
                }
                for p, n in sorted(plan_counts.items(), key=lambda kv: -kv[1])
            ],
        },
        "payment_problems": problems,
        "renewals_14d": renewals,
        "fx": {"rates": rates},
    }
