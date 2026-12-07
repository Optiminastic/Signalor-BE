"""AI usage per account, from the per-call meter (``AIUsageEvent``).

Every figure is a sum of charges the AI provider reported; nothing is
estimated. The "AI budget" columns are a different number on purpose: they are
what the budget fuse counts (``AnalysisRun.llm_cost_usd`` over 30 days), shown
so staff see the same figure that blocks a customer.
"""

from __future__ import annotations

from datetime import date, timedelta

from django.db.models import Count, Max, Q, Sum
from django.db.models.functions import TruncDate
from django.utils import timezone

from core.llm.usage import FEATURE_LABELS

from ..models import AIUsageEvent

WINDOWS = (7, 30, 90)
NEAR_BUDGET_PCT = 80.0

# Spike rule: last 24 hours against the account's average day over the 14 days
# before that. Absolute floors keep pennies from paging anyone.
SPIKE_MULTIPLIER = 3.0
SPIKE_MIN_USD = 2.0
SPIKE_NEW_ACCOUNT_USD = 10.0  # no history yet: flag a large first day on its own
SPIKE_BASELINE_DAYS = 14

USER_FLAGS = {"near_budget", "over_budget", "spike"}
USER_SORTS = {"spend", "calls", "last_used", "budget", "email"}


def _r(value, places: int = 4) -> float:
    return round(float(value or 0.0), places)


def _since(days: int):
    return timezone.now() - timedelta(days=days)


def tracking_since():
    first = AIUsageEvent.objects.order_by("created_at").values_list("created_at", flat=True).first()
    return first


def _sums(qs) -> dict:
    agg = qs.aggregate(
        spend=Sum("cost_usd"),
        calls=Count("id"),
        failed=Count("id", filter=Q(ok=False)),
        tokens_in=Sum("prompt_tokens"),
        tokens_out=Sum("completion_tokens"),
        cached=Sum("cached_tokens"),
        ms=Sum("duration_ms"),
    )
    calls = agg["calls"] or 0
    return {
        "spend_usd": _r(agg["spend"]),
        "calls": calls,
        "failed_calls": agg["failed"] or 0,
        "tokens_in": agg["tokens_in"] or 0,
        "tokens_out": agg["tokens_out"] or 0,
        "cached_tokens": agg["cached"] or 0,
        "avg_cost_per_call_usd": _r((agg["spend"] or 0) / calls) if calls else 0.0,
        "avg_duration_ms": int((agg["ms"] or 0) / calls) if calls else 0,
    }


def _daily(qs, days: int) -> list[dict]:
    rows = {
        r["day"]: r
        for r in qs.annotate(day=TruncDate("created_at"))
        .values("day")
        .annotate(spend=Sum("cost_usd"), calls=Count("id"))
        .order_by("day")
    }
    today = timezone.localdate()
    out = []
    for offset in range(days - 1, -1, -1):
        d: date = today - timedelta(days=offset)
        row = rows.get(d) or {}
        out.append({"date": d.isoformat(), "spend_usd": _r(row.get("spend")), "calls": row.get("calls", 0)})
    return out


def _breakdown(qs, field: str, total: float, limit: int | None = None) -> list[dict]:
    rows = qs.values(field).annotate(spend=Sum("cost_usd"), calls=Count("id")).order_by("-spend", field)
    out = []
    for r in rows[:limit] if limit else rows:
        key = r[field] or ""
        item = {
            "key": key,
            "spend_usd": _r(r["spend"]),
            "calls": r["calls"],
            "share_pct": round(100 * (r["spend"] or 0) / total, 1) if total else 0.0,
        }
        if field == "feature":
            item["label"] = FEATURE_LABELS.get(key, key.replace("_", " ").title() or "Other")
        else:
            item["label"] = key or "Unknown model"
        out.append(item)
    return out


def spikes(now=None) -> dict[str, dict]:
    """Accounts whose last-24-hour spend jumped. ``{email: {last_24h_usd, baseline_daily_usd}}``."""
    now = now or timezone.now()
    day_ago = now - timedelta(hours=24)
    base_start = day_ago - timedelta(days=SPIKE_BASELINE_DAYS)
    recent = dict(
        AIUsageEvent.objects.filter(created_at__gte=day_ago)
        .exclude(email="")
        .values_list("email")
        .annotate(s=Sum("cost_usd"))
        .values_list("email", "s")
    )
    if not recent:
        return {}
    prior = dict(
        AIUsageEvent.objects.filter(created_at__gte=base_start, created_at__lt=day_ago, email__in=list(recent))
        .values_list("email")
        .annotate(s=Sum("cost_usd"))
        .values_list("email", "s")
    )
    out = {}
    for email, last in recent.items():
        last = float(last or 0)
        baseline = float(prior.get(email) or 0) / SPIKE_BASELINE_DAYS
        if baseline > 0:
            hit = last >= SPIKE_MIN_USD and last >= SPIKE_MULTIPLIER * baseline
        else:
            hit = last >= SPIKE_NEW_ACCOUNT_USD
        if hit:
            out[email] = {"last_24h_usd": _r(last), "baseline_daily_usd": _r(baseline)}
    return out


def _roster_by_email() -> dict:
    from .users import build_roster

    return {r.email.lower(): r for r in build_roster()}


def user_rows(days: int) -> list[dict]:
    """One row per account with AI usage in the window, joined to plan and budget."""
    qs = AIUsageEvent.objects.filter(created_at__gte=_since(days)).exclude(email="")
    agg = list(
        qs.values("email").annotate(
            spend=Sum("cost_usd"),
            calls=Count("id"),
            failed=Count("id", filter=Q(ok=False)),
            tokens=Sum("prompt_tokens") + Sum("completion_tokens"),
            last=Max("created_at"),
            runs=Count("run_id", distinct=True),
        )
    )
    top_feature: dict[str, tuple[str, float]] = {}
    for r in qs.values("email", "feature").annotate(s=Sum("cost_usd")):
        cur = top_feature.get(r["email"])
        if cur is None or (r["s"] or 0) > cur[1]:
            top_feature[r["email"]] = (r["feature"], r["s"] or 0)
    roster = _roster_by_email()
    spiking = spikes()
    rows = []
    for r in agg:
        email = r["email"]
        u = roster.get(email)
        feature = top_feature.get(email, ("other", 0))[0]
        rows.append(
            {
                "email": email,
                "known_account": u is not None,
                "plan": u.plan if u else "unknown",
                "plan_label": u.plan_label if u else "Unknown account",
                "is_internal": bool(u and u.is_internal),
                "spend_usd": _r(r["spend"]),
                "calls": r["calls"],
                "failed_calls": r["failed"],
                "tokens": r["tokens"] or 0,
                "analyses": r["runs"],
                "top_feature": feature,
                "top_feature_label": FEATURE_LABELS.get(feature, "Other"),
                "last_used_at": r["last"],
                "budget_usd": u.ai_budget_usd if u else None,
                "budget_spent_30d_usd": _r(u.llm_spend_30d) if u else 0.0,
                "budget_pct": u.ai_budget_pct if u else None,
                "spike": spiking.get(email),
            }
        )
    return rows


def filter_and_sort(
    rows: list[dict], *, q: str = "", plan: str = "", flag: str = "", sort: str = "spend", descending: bool = True
) -> list[dict]:
    q = q.strip().lower()
    if q:
        rows = [r for r in rows if q in r["email"]]
    if plan:
        rows = [r for r in rows if r["plan"] == plan]
    if flag == "near_budget":
        rows = [r for r in rows if r["budget_pct"] is not None and r["budget_pct"] >= NEAR_BUDGET_PCT]
    elif flag == "over_budget":
        rows = [r for r in rows if r["budget_pct"] is not None and r["budget_pct"] >= 100]
    elif flag == "spike":
        rows = [r for r in rows if r["spike"]]
    keys = {
        "spend": lambda r: r["spend_usd"],
        "calls": lambda r: r["calls"],
        "last_used": lambda r: r["last_used_at"].timestamp() if r["last_used_at"] else 0,
        "budget": lambda r: r["budget_pct"] or 0.0,
        "email": lambda r: r["email"],
    }
    key = keys.get(sort if sort in USER_SORTS else "spend")
    return sorted(rows, key=key, reverse=descending)


def overview(days: int) -> dict:
    qs = AIUsageEvent.objects.filter(created_at__gte=_since(days))
    totals = _sums(qs)
    rows = user_rows(days)
    spend_sorted = sorted((r["spend_usd"] for r in rows), reverse=True)
    attributed = sum(spend_sorted)
    unattributed = _r(qs.filter(email="").aggregate(s=Sum("cost_usd"))["s"])
    totals.update(
        {
            "active_users": len(rows),
            "unattributed_usd": unattributed,
            "top10_share_pct": round(100 * sum(spend_sorted[:10]) / attributed, 1) if attributed else 0.0,
            "near_budget_users": sum(
                1 for r in rows if r["budget_pct"] is not None and r["budget_pct"] >= NEAR_BUDGET_PCT
            ),
            "spiking_users": sum(1 for r in rows if r["spike"]),
        }
    )
    return {
        "days": days,
        "tracking_since": tracking_since(),
        "totals": totals,
        "daily": _daily(qs, days),
        "features": _breakdown(qs, "feature", totals["spend_usd"]),
        "models": _breakdown(qs, "model", totals["spend_usd"], limit=8),
    }


def account(email: str, days: int) -> dict:
    """One account's AI usage: totals, breakdowns, costliest analyses, latest calls."""
    from apps.analyzer.models import AnalysisRun
    from apps.analyzer.services.llm_spend import WINDOW_DAYS, limit_for, spend_since

    qs = AIUsageEvent.objects.filter(email=email, created_at__gte=_since(days))
    totals = _sums(qs)
    run_rows = list(
        qs.exclude(run_id__isnull=True)
        .values("run_id")
        .annotate(spend=Sum("cost_usd"), calls=Count("id"), last=Max("created_at"))
        .order_by("-spend")[:10]
    )
    runs = {
        r.pk: r
        for r in AnalysisRun.objects.filter(pk__in=[x["run_id"] for x in run_rows]).only(
            "id", "slug", "url", "status", "created_at"
        )
    }
    top_runs = []
    for x in run_rows:
        run = runs.get(x["run_id"])
        top_runs.append(
            {
                "run_id": x["run_id"],
                "slug": run.slug if run else "",
                "url": run.url if run else "",
                "status": run.status if run else "deleted",
                "started_at": run.created_at if run else None,
                "spend_usd": _r(x["spend"]),
                "calls": x["calls"],
            }
        )
    recent = [
        {
            "at": e.created_at,
            "feature": e.feature,
            "feature_label": FEATURE_LABELS.get(e.feature, "Other"),
            "purpose": e.purpose,
            "model": e.model,
            "tokens_in": e.prompt_tokens,
            "tokens_out": e.completion_tokens,
            "cost_usd": _r(e.cost_usd, 5),
            "duration_ms": e.duration_ms,
            "ok": e.ok,
            "web_search": e.web_search,
        }
        for e in qs.order_by("-created_at")[:50]
    ]
    limit = limit_for(email)
    spent = spend_since(email)
    budget_usd = None if limit <= 0 else _r(limit, 2)
    return {
        "email": email,
        "days": days,
        "tracking_since": tracking_since(),
        "totals": totals,
        "daily": _daily(qs, days),
        "features": _breakdown(qs, "feature", totals["spend_usd"]),
        "models": _breakdown(qs, "model", totals["spend_usd"]),
        "top_runs": top_runs,
        "recent_calls": recent,
        "budget": {
            "window_days": WINDOW_DAYS,
            "limit_usd": budget_usd,
            "spent_usd": _r(spent, 2),
            "pct": round(100 * spent / limit, 1) if limit > 0 else None,
        },
        "spike": spikes().get(email),
    }

