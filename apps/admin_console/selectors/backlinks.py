"""Backlink marketplace: vendors, the domains each one sells, and orders.

Read-only. Prices are stored in minor units (cents) in the vendor's currency.
Per-domain figures stay in that currency; vendor and overall money totals are
converted to GBP at the console's fixed rates (``money.fx_rates``), and orders
in a currency with no rate are counted, never silently converted.

An order stores what the customer paid (``price_cents``, the retail price at
the time) but not what the vendor charged, so order cost is estimated from the
domain's *current* wholesale price. The page says so.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import timedelta

from django.db.models import Count, F, Max, Min, Q
from django.utils import timezone

from apps.analyzer.models.backlinks import BacklinkOrder, BacklinkProduct, BacklinkProvider

from .money import fx_rates, to_gbp

WINDOWS = (30, 90, 365)
# Orders that committed money with the vendor.
SPEND_STATUSES = (
    BacklinkOrder.Status.QUEUED,
    BacklinkOrder.Status.IN_PROGRESS,
    BacklinkOrder.Status.DELIVERED,
)
OPEN_STATUSES = (BacklinkOrder.Status.QUEUED, BacklinkOrder.Status.IN_PROGRESS)
# An open order is "stuck" once it is this many days past the vendor's lead time.
STUCK_GRACE_DAYS = 7
RECENT_ORDERS = 25

DOMAIN_SORTS = {
    "domain": "domain",
    "vendor": "provider__display_name",
    "wholesale": "wholesale_price_cents",
    "retail": "retail_price_cents",
    "margin": "margin_cents",
    "da": "domain_authority",
    "traffic": "monthly_traffic",
    "lead_time": "lead_time_days",
    "orders": "order_count",
}


def _money(cents: int | None) -> float | None:
    return None if cents is None else round(cents / 100, 2)


def _pct(part: float, whole: float) -> float | None:
    return round(part / whole * 100, 1) if whole else None


def _is_stuck(order: BacklinkOrder, now) -> bool:
    if order.status not in OPEN_STATUSES:
        return False
    started = order.ordered_at or order.created_at
    lead = order.product.lead_time_days or 0
    return started + timedelta(days=lead + STUCK_GRACE_DAYS) < now


def _order_row(o: BacklinkOrder, now) -> dict:
    return {
        "id": o.pk,
        "email": o.user_email,
        "vendor": o.provider.display_name,
        "vendor_slug": o.provider.slug,
        "domain": o.product.domain,
        "link_type": o.product.get_link_type_display(),
        "status": o.status,
        "status_label": o.get_status_display(),
        "price": _money(o.price_cents),
        "est_cost": _money(o.product.wholesale_price_cents),
        "currency": o.currency,
        "created_at": o.created_at,
        "ordered_at": o.ordered_at,
        "delivered_at": o.delivered_at,
        "proof_url": o.proof_url,
        "error": (o.error_message or "")[:300],
        "stuck": _is_stuck(o, now),
    }


def overview(days: int = 90) -> dict:
    now = timezone.now()
    since = now - timedelta(days=days)
    rates = fx_rates()

    catalog = {
        row["provider"]: row
        for row in BacklinkProduct.objects.values("provider").annotate(
            domains=Count("id"),
            min_wholesale=Min("wholesale_price_cents"),
            max_wholesale=Max("wholesale_price_cents"),
            min_retail=Min("retail_price_cents"),
            max_retail=Max("retail_price_cents"),
            refreshed_at=Max("last_seen_at"),
        )
    }
    # Each vendor's most common currency, for its price range.
    currency_of: dict[int, str] = {}
    for row in BacklinkProduct.objects.values("provider", "currency").annotate(n=Count("id")).order_by("-n"):
        currency_of.setdefault(row["provider"], row["currency"])

    window_orders = list(
        BacklinkOrder.objects.filter(created_at__gte=since).select_related("provider", "product")
    )
    open_orders = list(
        BacklinkOrder.objects.filter(status__in=OPEN_STATUSES).select_related("provider", "product")
    )

    per_vendor: dict[int, dict] = defaultdict(
        lambda: {"orders": 0, "spend_orders": 0, "spend_gbp": 0.0, "revenue_gbp": 0.0, "unconverted": 0}
    )
    totals = {"orders": 0, "spend_orders": 0, "spend_gbp": 0.0, "revenue_gbp": 0.0, "unconverted": 0}
    for o in window_orders:
        for bucket in (per_vendor[o.provider_id], totals):
            bucket["orders"] += 1
        if o.status not in SPEND_STATUSES:
            continue
        revenue = to_gbp(o.price_cents / 100, o.currency, rates)
        cost = to_gbp(o.product.wholesale_price_cents / 100, o.product.currency, rates)
        for bucket in (per_vendor[o.provider_id], totals):
            bucket["spend_orders"] += 1
            if revenue is None or cost is None:
                bucket["unconverted"] += 1
            else:
                bucket["revenue_gbp"] += revenue
                bucket["spend_gbp"] += cost

    open_by_vendor: dict[int, int] = defaultdict(int)
    stuck = []
    for o in open_orders:
        open_by_vendor[o.provider_id] += 1
        if _is_stuck(o, now):
            stuck.append(_order_row(o, now))

    vendors = []
    for p in BacklinkProvider.objects.all():
        c = catalog.get(p.pk, {})
        v = per_vendor.get(p.pk) or {"orders": 0, "spend_orders": 0, "spend_gbp": 0.0, "revenue_gbp": 0.0, "unconverted": 0}
        margin = v["revenue_gbp"] - v["spend_gbp"]
        vendors.append(
            {
                "slug": p.slug,
                "name": p.display_name,
                "enabled": p.is_enabled,
                "homepage_url": p.homepage_url,
                "domains": c.get("domains", 0),
                "currency": currency_of.get(p.pk, "USD"),
                "wholesale_min": _money(c.get("min_wholesale")),
                "wholesale_max": _money(c.get("max_wholesale")),
                "retail_min": _money(c.get("min_retail")),
                "retail_max": _money(c.get("max_retail")),
                "catalog_refreshed_at": c.get("refreshed_at"),
                "orders": v["orders"],
                "paid_orders": v["spend_orders"],
                "open_orders": open_by_vendor.get(p.pk, 0),
                "spend_gbp": round(v["spend_gbp"], 2),
                "revenue_gbp": round(v["revenue_gbp"], 2),
                "margin_gbp": round(margin, 2),
                "margin_pct": _pct(margin, v["revenue_gbp"]),
                "unconverted": v["unconverted"],
            }
        )

    margin = totals["revenue_gbp"] - totals["spend_gbp"]
    recent = (
        BacklinkOrder.objects.filter(created_at__gte=since)
        .select_related("provider", "product")
        .order_by("-created_at")[:RECENT_ORDERS]
    )
    return {
        "days": days,
        "totals": {
            "vendors": len(vendors),
            "vendors_enabled": sum(1 for v in vendors if v["enabled"]),
            "domains": sum(v["domains"] for v in vendors),
            "orders": totals["orders"],
            "paid_orders": totals["spend_orders"],
            "open_orders": len(open_orders),
            "stuck_orders": len(stuck),
            "spend_gbp": round(totals["spend_gbp"], 2),
            "revenue_gbp": round(totals["revenue_gbp"], 2),
            "margin_gbp": round(margin, 2),
            "margin_pct": _pct(margin, totals["revenue_gbp"]),
            "unconverted": totals["unconverted"],
        },
        "vendors": vendors,
        "stuck": stuck[:50],
        "recent_orders": [_order_row(o, now) for o in recent],
        "stuck_grace_days": STUCK_GRACE_DAYS,
    }


def domains_queryset(*, vendor: str = "", q: str = "", link_type: str = "", sort: str = "margin", descending: bool = True):
    qs = BacklinkProduct.objects.select_related("provider").annotate(
        margin_cents=F("retail_price_cents") - F("wholesale_price_cents"),
        order_count=Count("orders", filter=Q(orders__status__in=SPEND_STATUSES)),
    )
    if vendor:
        qs = qs.filter(provider__slug=vendor)
    if q:
        qs = qs.filter(Q(domain__icontains=q) | Q(title__icontains=q))
    if link_type in BacklinkProduct.LinkType.values:
        qs = qs.filter(link_type=link_type)
    field = DOMAIN_SORTS.get(sort, "margin_cents")
    ordering = F(field).desc(nulls_last=True) if descending else F(field).asc(nulls_last=True)
    return qs.order_by(ordering, "domain", "pk")


def domain_row(p: BacklinkProduct) -> dict:
    margin = p.retail_price_cents - p.wholesale_price_cents
    return {
        "id": p.pk,
        "vendor": p.provider.display_name,
        "vendor_slug": p.provider.slug,
        "domain": p.domain,
        "title": p.title,
        "link_type": p.link_type,
        "link_type_label": p.get_link_type_display(),
        "domain_authority": p.domain_authority,
        "domain_rank": p.domain_rank,
        "monthly_traffic": p.monthly_traffic,
        "do_follow": p.do_follow,
        "country": p.country,
        "language": p.language,
        "wholesale": _money(p.wholesale_price_cents),
        "retail": _money(p.retail_price_cents),
        "margin": _money(margin),
        "margin_pct": _pct(margin, p.retail_price_cents),
        "currency": p.currency,
        "lead_time_days": p.lead_time_days,
        "orders": getattr(p, "order_count", 0),
        "last_seen_at": p.last_seen_at,
    }


def vendor_options() -> list[dict]:
    return [{"slug": s, "name": n} for s, n in BacklinkProvider.objects.values_list("slug", "display_name")]


def link_type_options() -> list[dict]:
    return [{"value": v, "label": label} for v, label in BacklinkProduct.LinkType.choices]
