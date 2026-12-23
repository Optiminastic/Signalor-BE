"""Shopping: how the brand's products show up in Google Shopping, from the latest check."""

from __future__ import annotations

from apps.signals.models import ShoppingCheck, ShoppingListing

from ..scope import BrandScope, Query

NOT_RUN = "no shopping check has finished yet"


def _latest(scope: BrandScope) -> ShoppingCheck | None:
    return (
        ShoppingCheck.objects.filter(organization=scope.organization, status=ShoppingCheck.Status.DONE)
        .order_by("-created_at")
        .first()
    )


def _headline(check: ShoppingCheck) -> dict:
    return {
        "checked": (check.finished_at or check.created_at).date().isoformat(),
        "market": check.market,
        "products_checked": check.products_checked,
        "found_in_shopping": check.found_count,
        "undercut_by_another_seller": check.undercut_count,
    }


def _listing(listing: ShoppingListing) -> dict:
    return {
        "search": listing.keyword,
        "found": listing.found,
        "rank": listing.rank,
        "price": str(listing.price) if listing.price is not None else None,
        "currency": listing.currency,
        "cheapest_other_seller": str(listing.cheapest_other) if listing.cheapest_other is not None else None,
        "is_cheapest": listing.is_cheapest,
        "rating": listing.rating,
        "reviews": listing.reviews_count,
    }


def summary(scope: BrandScope) -> dict | str:
    check = _latest(scope)
    return _headline(check) if check else NOT_RUN


def detail(scope: BrandScope, query: Query) -> dict:
    check = _latest(scope)
    if check is None:
        return {"status": NOT_RUN}
    listings = check.listings.filter(state=ShoppingListing.State.DONE)
    if query.focus:
        listings = listings.filter(keyword__icontains=query.focus)
    return {**_headline(check), "products": [_listing(row) for row in listings.order_by("id")[: query.limit]]}
