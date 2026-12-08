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

from django.db.models import (
    Count,
    ExpressionWrapper,
    F,
    FloatField,
    Func,
    IntegerField,
    Max,
    Min,
    OuterRef,
    Q,
    Subquery,
    Value,
)
from django.db.models.functions import Coalesce, Concat, Lower, NullIf, Replace
from django.utils import timezone

from apps.analyzer.models import PromptCitation
from apps.analyzer.models.backlinks import BacklinkOrder, BacklinkProduct, BacklinkProvider, BacklinkSnapshot
from apps.analyzer.services.backlink_authority import SNAPSHOT_TTL

from ..backlink_fields import DOMAIN_TYPES, LINK_RELS, rel_of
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
    "dr": "domain_rank",
    "referring_domains": "snap_rd",
    "ai_citations": "ai_citations",
    "value": "cost_per_da",
}
# Sorts whose natural reading is smallest first (cheapest per DA point, A to Z).
ASCENDING_SORTS = {"value", "domain"}
FOLLOW_FILTERS = {"dofollow": True, "nofollow": False}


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
            min_retail=Min("retail_price_cents", filter=Q(retail_price_cents__gt=0)),
            max_retail=Max("retail_price_cents", filter=Q(retail_price_cents__gt=0)),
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

    from apps.integrations.services.backlink_providers import all_provider_slugs

    integrated = set(all_provider_slugs())
    vendors = []
    for p in BacklinkProvider.objects.all():
        c = catalog.get(p.pk, {})
        v = per_vendor.get(p.pk) or {
            "orders": 0,
            "spend_orders": 0,
            "spend_gbp": 0.0,
            "revenue_gbp": 0.0,
            "unconverted": 0,
        }
        margin = v["revenue_gbp"] - v["spend_gbp"]
        vendors.append(
            {
                "slug": p.slug,
                "name": p.display_name,
                "enabled": p.is_enabled,
                # Customer orders go through a vendor integration; without one the vendor must stay off.
                "integrated": p.slug in integrated,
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


def _normalised_domain():
    """Lowercase, without a leading ``www.``: the key BacklinkSnapshot uses."""
    return Replace(Lower("domain"), Value("www."), Value(""))


def _with_niche(qs, niche: str):
    """Products tagged ``niche``. Done in Python: JSON containment isn't portable."""
    niche = niche.strip().lower()
    ids = [
        pk
        for pk, tags in qs.values_list("pk", "niche_tags")
        if niche in {str(t).lower() for t in (tags or [])}
    ]
    return qs.filter(pk__in=ids)


def domains_queryset(
    *,
    vendor: str = "",
    q: str = "",
    link_type: str = "",
    country: str = "",
    niche: str = "",
    follow: str = "",
    rel: str = "",
    domain_type: str = "",
    sort: str = "margin",
    descending: bool | None = None,
):
    snap = BacklinkSnapshot.objects.filter(domain=OuterRef("norm_domain"))
    cited = (
        PromptCitation.objects.filter(
            Q(domain=OuterRef("norm_domain")) | Q(domain=Concat(Value("www."), OuterRef("norm_domain")))
        )
        .order_by()
        .annotate(n=Func(F("pk"), function="COUNT"))
        .values("n")
    )
    qs = BacklinkProduct.objects.select_related("provider").annotate(
        norm_domain=_normalised_domain(),
        margin_cents=F("retail_price_cents") - F("wholesale_price_cents"),
        order_count=Count("orders", filter=Q(orders__status__in=SPEND_STATUSES)),
        snap_rd=Subquery(snap.values("referring_domains")[:1], output_field=IntegerField()),
        snap_backlinks=Subquery(snap.values("backlinks")[:1], output_field=IntegerField()),
        snap_rank=Subquery(snap.values("rank")[:1], output_field=IntegerField()),
        snap_at=Subquery(snap.values("fetched_at")[:1]),
        ai_citations=Coalesce(Subquery(cited, output_field=IntegerField()), 0),
        cost_per_da=ExpressionWrapper(
            F("wholesale_price_cents") * 1.0 / NullIf(F("domain_authority"), 0), output_field=FloatField()
        ),
    )
    if vendor:
        qs = qs.filter(provider__slug=vendor)
    if q:
        qs = qs.filter(Q(domain__icontains=q) | Q(title__icontains=q))
    if link_type in BacklinkProduct.LinkType.values:
        qs = qs.filter(link_type=link_type)
    if country:
        qs = qs.filter(country__iexact=country)
    if follow in FOLLOW_FILTERS:
        qs = qs.filter(do_follow=FOLLOW_FILTERS[follow])
    if rel in LINK_RELS:
        match = Q(extras__link_rel=rel)
        if rel in ("follow", "nofollow"):  # rows from before link types: go by do_follow
            match |= Q(extras__link_rel__isnull=True, do_follow=rel == "follow")
        qs = qs.filter(match)
    if domain_type in DOMAIN_TYPES:
        qs = qs.filter(extras__domain_type=domain_type)
    if niche:
        qs = _with_niche(qs, niche)
    key = sort if sort in DOMAIN_SORTS else "margin"
    if descending is None:
        descending = key not in ASCENDING_SORTS
    field = DOMAIN_SORTS[key]
    ordering = F(field).desc(nulls_last=True) if descending else F(field).asc(nulls_last=True)
    return qs.order_by(ordering, "domain", "pk")


def domain_row(p: BacklinkProduct) -> dict:
    priced = p.retail_price_cents > 0
    margin = p.retail_price_cents - p.wholesale_price_cents if priced else None
    extras = p.extras or {}
    rel = rel_of(p)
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
        "link_rel": rel,
        "link_rel_label": LINK_RELS[rel],
        "domain_type": extras.get("domain_type") or None,
        "domain_type_label": DOMAIN_TYPES.get(extras.get("domain_type") or ""),
        "spam_score": extras.get("spam_score"),
        "country": p.country,
        "language": p.language,
        "wholesale": _money(p.wholesale_price_cents),
        "retail": _money(p.retail_price_cents) if priced else None,
        "margin": _money(margin),
        "margin_pct": _pct(margin, p.retail_price_cents) if priced else None,
        "currency": p.currency,
        "lead_time_days": p.lead_time_days,
        "orders": getattr(p, "order_count", 0),
        "niche_tags": [str(t) for t in (p.niche_tags or [])][:10],
        "sku": p.sku,
        "cost_per_da": _money(round(p.wholesale_price_cents / p.domain_authority))
        if p.domain_authority
        else None,
        "ai_citations": getattr(p, "ai_citations", 0) or 0,
        "strength": _strength(p),
        "last_seen_at": p.last_seen_at,
    }


def _strength(p: BacklinkProduct) -> dict | None:
    """DataForSEO's independent numbers for the domain, if we have them."""
    fetched = getattr(p, "snap_at", None)
    if fetched is None:
        return None
    return {
        "referring_domains": p.snap_rd or 0,
        "backlinks": p.snap_backlinks or 0,
        "rank": p.snap_rank or 0,
        "fetched_at": fetched,
        "stale": fetched < timezone.now() - SNAPSHOT_TTL,
    }


def vendor_options() -> list[dict]:
    return [{"slug": s, "name": n} for s, n in BacklinkProvider.objects.values_list("slug", "display_name")]


def link_type_options() -> list[dict]:
    return [{"value": v, "label": label} for v, label in BacklinkProduct.LinkType.choices]


def facet_options(vendor: str = "") -> dict:
    """Countries and niches present in the (vendor's) catalog, for the filters."""
    qs = BacklinkProduct.objects.all()
    if vendor:
        qs = qs.filter(provider__slug=vendor)
    countries: set[str] = set()
    niches: set[str] = set()
    for country, tags in qs.values_list("country", "niche_tags"):
        if country:
            countries.add(country.upper())
        niches.update(str(t).lower() for t in (tags or []) if t)
    return {
        "countries": [{"value": c, "label": c} for c in sorted(countries)],
        "niches": [{"value": n, "label": n.capitalize()} for n in sorted(niches)],
    }
