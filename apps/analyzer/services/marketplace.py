"""Backlink marketplace: what customers can buy, priced in credits, and ordering.

Customers see one row per domain (the cheapest listing when several vendors sell
it) and never a vendor's name or cost. Prices are converted to credits with
``apps.accounts.credits.credits_for_price``. An order holds its credits from the
brand owner's wallet in the same transaction that creates it; an order that ends
without delivery gives them back (see ``release_closed_order``).
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, replace
from urllib.parse import urlparse

from django.db import transaction
from django.utils import timezone

from apps.accounts import credits

logger = logging.getLogger(__name__)

PAGE_SIZE = 25  # customers can pick 50 (MAX_PAGE_SIZE) in the marketplace
MAX_PAGE_SIZE = 50
SORTS = {"authority", "traffic", "price_low", "price_high", "domain"}
CLOSED_WITHOUT_DELIVERY = {"rejected", "cancelled", "refunded"}
CANCELLABLE = {"queued"}
LINK_RELS = {"follow": "Follow", "nofollow": "NoFollow", "sponsored": "Sponsored", "ugc": "UGC"}
_WORD = re.compile(r"[a-z]{3,}")


class OrderError(Exception):
    """A customer-facing reason an order can't be placed."""


@dataclass(frozen=True)
class Filters:
    q: str = ""
    # Several values in one group mean "any of these"; groups are combined with "and".
    niches: tuple[str, ...] = ()
    countries: tuple[str, ...] = ()
    spam: tuple[str, ...] = ()
    cited_only: bool = False
    link_type: str = ""
    min_authority: int | None = None
    max_authority: int | None = None
    min_traffic: int | None = None
    max_credits: int | None = None
    dofollow: bool | None = None
    sort: str = "authority"


def bare_domain(value: str) -> str:
    raw = (value or "").strip().lower()
    host = urlparse(raw if "//" in raw else f"//{raw}").netloc or raw
    return host.split(":")[0].removeprefix("www.").strip(".")


def wallet_email_for(run) -> str:
    """The account that pays: the brand's owner, else whoever ran the analysis."""
    org = getattr(run, "organization", None)
    return ((getattr(org, "owner_email", "") if org else "") or run.email or "").strip().lower()


# ─── Listing ────────────────────────────────────────────────────────────────


def _priced_products(filters: Filters | None = None):
    from apps.analyzer.models import BacklinkProduct

    qs = BacklinkProduct.objects.filter(retail_price_cents__gt=0, provider__is_enabled=True)
    if filters is None:
        return qs
    if filters.q:
        qs = qs.filter(domain__icontains=bare_domain(filters.q) or filters.q.strip().lower())
    if filters.link_type:
        qs = qs.filter(link_type=filters.link_type)
    if filters.min_authority is not None:
        qs = qs.filter(domain_authority__gte=filters.min_authority)
    if filters.max_authority is not None:
        qs = qs.filter(domain_authority__lte=filters.max_authority)
    if filters.min_traffic is not None:
        qs = qs.filter(monthly_traffic__gte=filters.min_traffic)
    if filters.dofollow is not None:
        qs = qs.filter(do_follow=filters.dofollow)
    return qs


def _credits(product) -> int | None:
    try:
        return credits.credits_for_price(product.retail_price_cents, product.currency)
    except credits.PriceNotConvertible:
        return None


def _cheapest_per_domain(products) -> dict[str, tuple[object, int]]:
    """{domain: (product, credits)} keeping the lowest credit price per domain."""
    best: dict[str, tuple[object, int]] = {}
    for product in products:
        price = _credits(product)
        if price is None:
            continue
        domain = bare_domain(product.domain)
        if domain and (domain not in best or price < best[domain][1]):
            best[domain] = (product, price)
    return best


def link_rel(product) -> str:
    """The link's real tag; listings saved before tags existed only know follow or nofollow."""
    rel = (product.extras or {}).get("link_rel")
    return rel if rel in LINK_RELS else ("follow" if product.do_follow else "nofollow")


def _spam_score(product) -> int | None:
    score = (product.extras or {}).get("spam_score")
    return score if isinstance(score, int) and not isinstance(score, bool) else None


def listing_row(product, price: int, *, ai_cited: bool = False) -> dict:
    return {
        "id": product.id,
        "domain": bare_domain(product.domain),
        "niches": [str(t) for t in (product.niche_tags or [])][:12],
        "authority": product.domain_authority,
        "domain_rating": product.domain_rank,
        "spam_score": _spam_score(product),
        "traffic": product.monthly_traffic,
        "link_type": product.link_type,
        "link_type_label": product.get_link_type_display(),
        "dofollow": product.do_follow,
        "link_rel_label": LINK_RELS[link_rel(product)],
        "country": (product.country or "").upper(),
        "turnaround_days": product.lead_time_days,
        "credits": price,
        "ai_cited": ai_cited,
    }


def _sort_key(sort: str):
    keys = {
        "traffic": lambda r: (-(r["traffic"] or 0), r["domain"]),
        "price_low": lambda r: (r["credits"], r["domain"]),
        "price_high": lambda r: (-r["credits"], r["domain"]),
        "domain": lambda r: r["domain"],
    }
    return keys.get(sort, lambda r: (-(r["authority"] or 0), r["domain"]))


def browse(
    filters: Filters, *, page: int = 1, page_size: int = PAGE_SIZE, ai_cited: set[str] | None = None
) -> dict:
    """One page of the catalogue, one row per domain, with the count behind every filter choice."""
    from .marketplace_facets import apply_filters, facets

    cited = ai_cited or set()
    best = _cheapest_per_domain(_priced_products(replace(filters, link_type="")).only(*_LISTING_FIELDS))
    everything = [
        listing_row(product, price, ai_cited=domain in cited)
        for domain, (product, price) in best.items()
        if filters.max_credits is None or price <= filters.max_credits
    ]
    rows = apply_filters(everything, filters)
    rows.sort(key=_sort_key(filters.sort))
    size = max(1, min(page_size, MAX_PAGE_SIZE))
    start = (max(1, page) - 1) * size
    return {
        "results": rows[start : start + size],
        "total": len(rows),
        "page": max(1, page),
        "page_size": size,
        "facets": facets(everything, filters),
    }


_LISTING_FIELDS = (
    "id",
    "domain",
    "niche_tags",
    "domain_authority",
    "domain_rank",
    "monthly_traffic",
    "link_type",
    "do_follow",
    "country",
    "lead_time_days",
    "retail_price_cents",
    "currency",
    "extras",
)


def catalogue() -> dict[str, tuple[object, int]]:
    """Every site for sale: {domain: (cheapest listing, credits)}."""
    return _cheapest_per_domain(_priced_products().only(*_LISTING_FIELDS))


def niches() -> list[str]:
    """Every niche on a for-sale listing, for the filter menu."""
    seen: dict[str, str] = {}
    for tags in _priced_products().values_list("niche_tags", flat=True):
        for tag in tags or []:
            label = str(tag).strip()
            if label:
                seen.setdefault(label.lower(), label)
    return sorted(seen.values(), key=str.lower)


# ─── Matching against Citation Gaps ─────────────────────────────────────────


def offers_for(domains: list[str]) -> dict[str, dict]:
    """{domain: listing row} for the given domains that we sell."""
    wanted = {bare_domain(d) for d in domains if d}
    if not wanted:
        return {}
    products = [p for p in _priced_products().only(*_LISTING_FIELDS) if bare_domain(p.domain) in wanted]
    return {
        domain: listing_row(p, price, ai_cited=True)
        for domain, (p, price) in _cheapest_per_domain(products).items()
    }


def _industry_words(run) -> set[str]:
    words: set[str] = set()
    for industry in run.competitors.exclude(industry="").values_list("industry", flat=True):
        words.update(_WORD.findall(industry.lower()))
    return words


def similar_offers(run, *, exclude: set[str], limit: int = 6) -> tuple[list[dict], str]:
    """Sites we can place the brand on that resemble its market.

    Returns ``(rows, basis)``: basis is ``"niche"`` when rows match the brand's
    industry (taken from its tracked competitors), else ``"popular"`` for the
    highest-authority listings. The UI labels them accordingly; neither is a
    claim that AI cites these sites.
    """
    words = _industry_words(run)
    best = _cheapest_per_domain(_priced_products().only(*_LISTING_FIELDS))
    pool = [(p, price) for domain, (p, price) in best.items() if domain not in exclude]

    def matches(product) -> bool:
        tags = " ".join(str(t).lower() for t in (product.niche_tags or []))
        return bool(words & set(_WORD.findall(tags)))

    in_niche = [(p, price) for p, price in pool if words and matches(p)]
    chosen, basis = (in_niche, "niche") if in_niche else (pool, "popular")
    chosen.sort(key=lambda pair: (-(pair[0].domain_authority or 0), bare_domain(pair[0].domain)))
    return [listing_row(p, price) for p, price in chosen[:limit]], basis


# ─── Orders ─────────────────────────────────────────────────────────────────


def _validate_target(run, target_url: str) -> str:
    url = (target_url or "").strip()
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise OrderError("Enter the full address of the page to link to, starting with https://.")
    brand = bare_domain(run.url)
    host = bare_domain(parsed.netloc)
    if brand and host != brand and not host.endswith(f".{brand}"):
        raise OrderError(f"The link must point to your own site ({brand}).")
    return url[:2048]


def place_order(run, *, product_id, target_url: str, anchor_text: str, notes: str, requested_by: str):
    """Create an order and hold its credits, atomically. Raises OrderError or InsufficientCredits."""
    from apps.analyzer.models import BacklinkOrder, BacklinkProduct

    anchor = (anchor_text or "").strip()
    if not anchor or len(anchor) > 300:
        raise OrderError("Enter the link text (anchor), up to 300 characters.")
    url = _validate_target(run, target_url)
    try:
        product = _priced_products().select_related("provider").get(id=int(product_id))
    except (BacklinkProduct.DoesNotExist, TypeError, ValueError) as exc:
        raise OrderError("That site is no longer available.") from exc
    price = _credits(product)
    if price is None:
        raise OrderError("That site can't be ordered right now.")
    payer = wallet_email_for(run)
    if not payer:
        raise OrderError("This brand has no account to charge.")

    with transaction.atomic():
        order = BacklinkOrder.objects.create(
            provider=product.provider,
            product=product,
            user_email=(requested_by or payer)[:254],
            analysis_run=run,
            target_url=url,
            anchor_text=anchor,
            notes_for_provider=(notes or "").strip()[:2000],
            status=BacklinkOrder.Status.QUEUED,
            price_cents=product.retail_price_cents,
            currency=product.currency,
            credits_charged=price,
            ordered_at=timezone.now(),
        )
        entry = credits.hold_for_order(payer, order.id, price)  # raises InsufficientCredits -> rollback
        order.payment_intent_id = f"credits:{entry.id}" if entry else ""
        order.save(update_fields=["payment_intent_id"])
    return order


def brand_orders(run):
    """Every order for this brand (all its runs), newest first."""
    from apps.analyzer.models import BacklinkOrder

    qs = BacklinkOrder.objects.select_related("product")
    if run.organization_id:
        return qs.filter(analysis_run__organization_id=run.organization_id)
    return qs.filter(analysis_run=run)


def cancel_order(run, order_id) -> object:
    """Customer cancel, only before work starts. Credits come back via the status change."""
    from apps.analyzer.models import BacklinkOrder

    order = brand_orders(run).filter(id=order_id).first()
    if order is None:
        raise BacklinkOrder.DoesNotExist
    if order.status not in CANCELLABLE or order.provider_order_id:
        raise OrderError("This order is already being worked on and can't be cancelled.")
    order.status = BacklinkOrder.Status.CANCELLED
    order.save(update_fields=["status"])
    return order


def release_closed_order(order) -> None:
    """Return a marketplace order's credits once it ends without delivery. Idempotent."""
    if order.credits_charged and order.status in CLOSED_WITHOUT_DELIVERY:
        credits.release_for_order(order.id, note=f"Order {order.get_status_display().lower()}")


STAGES = {
    "queued": "Placed",
    "in_progress": "In progress",
    "delivered": "Delivered",
    "rejected": "Couldn't be done",
    "cancelled": "Cancelled",
    "refunded": "Refunded",
    "pending_payment": "Awaiting payment",
    "draft": "Draft",
}


def order_row(order) -> dict:
    """The customer's view of an order: no vendor, no cost."""
    return {
        "id": order.id,
        "domain": bare_domain(order.product.domain),
        "link_type_label": order.product.get_link_type_display(),
        "target_url": order.target_url,
        "anchor_text": order.anchor_text,
        "status": order.status,
        "status_label": STAGES.get(order.status, order.status),
        "credits": order.credits_charged,
        "proof_url": order.proof_url if order.status == "delivered" else "",
        "problem": order.error_message if order.status in CLOSED_WITHOUT_DELIVERY else "",
        "credits_returned": order.status in CLOSED_WITHOUT_DELIVERY and order.credits_charged > 0,
        "can_cancel": order.status in CANCELLABLE and not order.provider_order_id,
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "delivered_at": order.delivered_at.isoformat() if order.delivered_at else None,
    }
