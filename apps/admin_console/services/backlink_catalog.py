"""Staff onboarding of backlink vendors and the domains they sell.

Customer orders never go straight to a vendor: each one waits in the admin panel.
Staff send an API vendor's orders with "Send to vendor" (``order_send``) and any other
vendor's in a work request (``vendor_requests``). So every vendor can be switched on;
one added here starts off until staff turn it on. Domains added to a vendor that *does*
have an integration carry the vendor's own listing ID (SKU), which its API needs.
"""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal

from django.conf import settings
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


def customer_price(cost: Decimal) -> Decimal:
    """What customers pay for a domain: our cost plus the commission, to the cent.

    Staff never type a customer price; it always follows the cost, so the margin
    is the same on every domain and changes in one place (BACKLINK_COMMISSION_PCT).
    """
    rate = Decimal(100 + settings.BACKLINK_COMMISSION_PCT) / 100
    return (cost * rate).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# Console routes under /backlinks/ that a vendor slug must not shadow.
RESERVED_SLUGS = {"new"}


def _unique_slug(name: str) -> str:
    base = (slugify(name).replace("-", "_") or "vendor")[:32]
    slug, n = base, 2
    while (
        slug in RESERVED_SLUGS or BacklinkProvider.objects.filter(slug=slug).exists() or has_integration(slug)
    ):
        slug = f"{base[:28]}_{n}"
        n += 1
    return slug


def _new_product(vendor: BacklinkProvider, row: dict, actor: str) -> BacklinkProduct:
    sku = row.get("sku") or f"{vendor.slug}-{row['domain']}-{row['link_type']}"
    if (
        not row.get("sku")
        and BacklinkProduct.objects.filter(
            provider=vendor, domain=row["domain"], link_type=row["link_type"]
        ).exists()
    ):
        raise ValidationError(
            f"{vendor.display_name} already sells a {row['link_type'].replace('_', ' ')} on {row['domain']}."
        )
    if BacklinkProduct.objects.filter(provider=vendor, sku=sku).exists():
        raise ValidationError(
            f"{row['domain']} uses a listing ID that's already taken at {vendor.display_name}."
        )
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
        retail_price_cents=_cents(customer_price(row["wholesale"])),
        currency=row.get("currency", "USD"),
        lead_time_days=row.get("lead_time_days", 7),
        extras={
            "source": "admin_console",
            "added_by": actor,
            "link_rel": row["link_rel"],
            "domain_type": row["domain_type"],
            "spam_score": row.get("spam_score"),
        },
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
        raise ValidationError(
            "That vendor or domain was just added by someone else. Reload and try again."
        ) from exc
    audit.record(
        actor_email=actor,
        action="backlink_vendor_created",
        target=vendor.slug,
        detail={"name": vendor.display_name, "domains": [p.domain for p in products]},
        request=request,
    )
    return {
        "slug": vendor.slug,
        "name": vendor.display_name,
        "enabled": vendor.is_enabled,
        "domains_added": len(products),
    }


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


def add_domains(vendor_slug: str, rows: list[dict], *, actor: str, request=None) -> dict:
    """Bulk add from an import. Each row is validated again; rows the vendor
    already sells are skipped (reported), the rest are saved together."""
    from ..serializers import BacklinkDomainRequestSerializer, first_error

    vendor = BacklinkProvider.objects.filter(slug=vendor_slug).first()
    if vendor is None:
        raise NotFoundError("No such vendor.")
    integrated = has_integration(vendor.slug)
    clean: list[dict] = []
    for i, raw in enumerate(rows, start=1):
        body = BacklinkDomainRequestSerializer(data=raw)
        if not body.is_valid():
            raise ValidationError(f"Row {i}: {first_error(body.errors)}")
        if integrated and not body.validated_data.get("sku"):
            raise ValidationError(
                f"Row {i} ({body.validated_data['domain']}): {vendor.display_name} needs its listing ID for every domain. Add a Listing ID column."
            )
        clean.append(body.validated_data)

    existing = set(BacklinkProduct.objects.filter(provider=vendor).values_list("domain", "link_type"))
    existing_skus = set(BacklinkProduct.objects.filter(provider=vendor).values_list("sku", flat=True))
    to_add, skipped = [], []
    for row in clean:
        sku = row.get("sku") or f"{vendor.slug}-{row['domain']}-{row['link_type']}"
        if (row["domain"], row["link_type"]) in existing or sku in existing_skus:
            skipped.append(row["domain"])
            continue
        existing.add((row["domain"], row["link_type"]))
        existing_skus.add(sku)
        to_add.append(row)
    try:
        with transaction.atomic():
            added = [_new_product(vendor, row, actor) for row in to_add]
    except IntegrityError as exc:
        raise ValidationError(
            "Some of these domains were just added by someone else. Reload and try again."
        ) from exc
    audit.record(
        actor_email=actor,
        action="backlink_domains_imported",
        target=vendor.slug,
        detail={"added": len(added), "skipped": len(skipped), "domains": [p.domain for p in added][:200]},
        request=request,
    )
    return {"added": len(added), "skipped": skipped[:200], "skipped_count": len(skipped)}


# Fields the domain form edits. Placement (link_type), title and language are
# not on the form, so an edit keeps whatever the domain already has.
_EDITABLE = (
    "domain",
    "sku",
    "domain_authority",
    "domain_rank",
    "monthly_traffic",
    "niche_tags",
    "country",
    "do_follow",
    "wholesale_price_cents",
    "retail_price_cents",
    "currency",
    "lead_time_days",
)
_EDITABLE_EXTRAS = ("link_rel", "domain_type", "spam_score")


def update_domain(vendor_slug: str, product_id: int, data: dict, *, actor: str, request=None) -> dict:
    """Replace a domain's editable fields with ``data`` (a validated domain form).

    The domain must belong to ``vendor_slug``: an id from another vendor is a 404.
    Past orders keep the price they were placed at (stored on the order).
    The customer price is recomputed from the cost (cost plus commission).
    """
    with transaction.atomic():
        product = (
            BacklinkProduct.objects.select_for_update()
            .select_related("provider")
            .filter(pk=product_id, provider__slug=vendor_slug)
            .first()
        )
        if product is None:
            raise NotFoundError("No such domain for this vendor.")
        vendor = product.provider
        sku = data.get("sku") or ""
        if has_integration(vendor.slug) and not sku:
            raise ValidationError(
                f"Enter {vendor.display_name}'s listing ID for this domain, so customer orders reach the right listing."
            )
        others = BacklinkProduct.objects.filter(provider=vendor).exclude(pk=product.pk)
        if others.filter(domain=data["domain"], link_type=product.link_type).exists():
            raise ValidationError(
                f"{vendor.display_name} already sells a {product.get_link_type_display().lower()} on {data['domain']}."
            )
        sku = sku or product.sku
        if others.filter(sku=sku).exists():
            raise ValidationError(
                f"{data['domain']} uses a listing ID that's already taken at {vendor.display_name}."
            )

        before = {f: getattr(product, f) for f in _EDITABLE} | {
            f: (product.extras or {}).get(f) for f in _EDITABLE_EXTRAS
        }
        product.domain = data["domain"]
        product.sku = sku
        product.domain_authority = data["domain_authority"]
        product.domain_rank = data["domain_rank"]
        product.monthly_traffic = data["monthly_traffic"]
        product.niche_tags = data["niche_tags"]
        product.country = data.get("country", "")
        product.do_follow = data["do_follow"]
        product.wholesale_price_cents = _cents(data["wholesale"])
        product.retail_price_cents = _cents(customer_price(data["wholesale"]))
        product.currency = data.get("currency", "USD")
        product.lead_time_days = data.get("lead_time_days", 7)
        product.extras = {
            **(product.extras or {}),
            "link_rel": data["link_rel"],
            "domain_type": data["domain_type"],
            "spam_score": data["spam_score"],
            "edited_by": actor,
        }
        try:
            product.save()
        except IntegrityError as exc:
            raise ValidationError(
                "That domain was just changed by someone else. Reload and try again."
            ) from exc
    after = {f: getattr(product, f) for f in _EDITABLE} | {f: product.extras.get(f) for f in _EDITABLE_EXTRAS}
    changed = {f: {"from": before[f], "to": after[f]} for f in after if before[f] != after[f]}
    if changed:
        audit.record(
            actor_email=actor,
            action="backlink_domain_edited",
            target=f"{vendor.slug}:{product.domain}",
            detail={"id": product.pk, "changed": changed},
            request=request,
        )
    return {"id": product.pk, "domain": product.domain, "vendor": vendor.slug, "changed": sorted(changed)}


def set_enabled(vendor_slug: str, enabled: bool, *, actor: str, request=None) -> dict:
    """Switch a vendor on (customers can buy its domains) or off (hidden from customers)."""
    vendor = BacklinkProvider.objects.filter(slug=vendor_slug).first()
    if vendor is None:
        raise NotFoundError("No such vendor.")
    if vendor.is_enabled != enabled:
        vendor.is_enabled = enabled
        vendor.save(update_fields=["is_enabled"])
        audit.record(
            actor_email=actor,
            action="backlink_vendor_on" if enabled else "backlink_vendor_off",
            target=f"vendor:{vendor.slug}",
            request=request,
        )
    return {"slug": vendor.slug, "enabled": vendor.is_enabled}
