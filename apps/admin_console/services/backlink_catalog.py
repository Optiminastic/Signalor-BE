"""Staff onboarding of backlink vendors and the domains they sell.

Safety rule: customer orders are placed through a vendor's integration
(``backlink_providers.get_client``). A vendor added here has none, so it is
created switched off and stays hidden from customers; turning it on would let
customers pay for links nobody can order. Domains added to a vendor that *does*
have an integration carry the vendor's own listing ID (SKU), which is what that
integration sends when a customer orders.
"""

from __future__ import annotations

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.utils.text import slugify

from apps.analyzer.models.backlinks import BacklinkProduct, BacklinkProvider
from shared.exceptions import NotFoundError, ValidationError

from . import audit


def has_integration(slug: str) -> bool:
    from apps.integrations.services.backlink_providers import all_provider_slugs

    return slug in all_provider_slugs()


def _cents(amount: Decimal) -> int:
    return int((amount * 100).quantize(Decimal("1")))


# Console routes under /backlinks/ that a vendor slug must not shadow.
RESERVED_SLUGS = {"new"}


def _unique_slug(name: str) -> str:
    base = (slugify(name).replace("-", "_") or "vendor")[:32]
    slug, n = base, 2
    while slug in RESERVED_SLUGS or BacklinkProvider.objects.filter(slug=slug).exists() or has_integration(slug):
        slug = f"{base[:28]}_{n}"
        n += 1
    return slug


def _new_product(vendor: BacklinkProvider, row: dict, actor: str) -> BacklinkProduct:
    sku = row.get("sku") or f"{vendor.slug}-{row['domain']}-{row['link_type']}"
    if not row.get("sku") and BacklinkProduct.objects.filter(provider=vendor, domain=row["domain"], link_type=row["link_type"]).exists():
        raise ValidationError(f"{vendor.display_name} already sells a {row['link_type'].replace('_', ' ')} on {row['domain']}.")
    if BacklinkProduct.objects.filter(provider=vendor, sku=sku).exists():
        raise ValidationError(f"{row['domain']} uses a listing ID that's already taken at {vendor.display_name}.")
    return BacklinkProduct.objects.create(
        provider=vendor,
        sku=sku,
        domain=row["domain"],
        title=row.get("title", ""),
        link_type=row["link_type"],
        domain_authority=row.get("domain_authority"),
        domain_rank=row.get("domain_rank"),
        monthly_traffic=row.get("monthly_traffic"),
        niche_tags=row.get("niche_tags", []),
        language=row.get("language", "en"),
        country=row.get("country", ""),
        do_follow=row.get("do_follow", True),
        wholesale_price_cents=_cents(row["wholesale"]),
        retail_price_cents=_cents(row["retail"]),
        currency=row.get("currency", "USD"),
        lead_time_days=row.get("lead_time_days", 7),
        extras={"source": "admin_console", "added_by": actor},
    )


def create_vendor(data: dict, *, actor: str, request=None) -> dict:
    """Create a vendor (switched off) and, optionally, its first domains, all or nothing."""
    name = data["display_name"].strip()
    if BacklinkProvider.objects.filter(display_name__iexact=name).exists():
        raise ValidationError(f"A vendor called {name} already exists.")
    try:
        with transaction.atomic():
            vendor = BacklinkProvider.objects.create(
                slug=_unique_slug(name),
                display_name=name,
                is_enabled=False,
                homepage_url=data.get("homepage_url", ""),
                notes=data.get("notes", ""),
            )
            products = [_new_product(vendor, row, actor) for row in data.get("domains", [])]
    except IntegrityError as exc:  # a concurrent create of the same slug/sku
        raise ValidationError("That vendor or domain was just added by someone else. Reload and try again.") from exc
    audit.record(
        actor_email=actor,
        action="backlink_vendor_created",
        target=vendor.slug,
        detail={"name": vendor.display_name, "domains": [p.domain for p in products]},
        request=request,
    )
    return {"slug": vendor.slug, "name": vendor.display_name, "enabled": vendor.is_enabled, "domains_added": len(products)}


def add_domain(vendor_slug: str, data: dict, *, actor: str, request=None) -> dict:
    vendor = BacklinkProvider.objects.filter(slug=vendor_slug).first()
    if vendor is None:
        raise NotFoundError("No such vendor.")
    if has_integration(vendor.slug) and not data.get("sku"):
        raise ValidationError(
            f"Enter {vendor.display_name}'s listing ID for this domain, so customer orders reach the right listing."
        )
    try:
        with transaction.atomic():
            product = _new_product(vendor, data, actor)
    except IntegrityError as exc:
        raise ValidationError("That domain was just added by someone else. Reload and try again.") from exc
    audit.record(
        actor_email=actor,
        action="backlink_domain_added",
        target=f"{vendor.slug}:{product.domain}",
        detail={
            "sku": product.sku,
            "link_type": product.link_type,
            "wholesale_cents": product.wholesale_price_cents,
            "retail_cents": product.retail_price_cents,
            "currency": product.currency,
        },
        request=request,
    )
    return {"id": product.pk, "domain": product.domain, "vendor": vendor.slug}
