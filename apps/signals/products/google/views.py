"""Google Shopping endpoints and the block added to the product audit payload."""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.signals.models import ShoppingCheck, ShoppingListing
from apps.signals.scoping import org_for
from core.permissions.throttling import ExpensiveThrottle

from .service import CheckRefused, is_configured, start_check

REFUSAL_STATUS = {
    "no_audit": status.HTTP_400_BAD_REQUEST,
    "not_configured": status.HTTP_503_SERVICE_UNAVAILABLE,
    "running": status.HTTP_409_CONFLICT,
    "too_soon": status.HTTP_429_TOO_MANY_REQUESTS,
    "budget": status.HTTP_429_TOO_MANY_REQUESTS,
}


def _decimal(value) -> str:
    return "" if value is None else str(value)


def _listing(li: ShoppingListing) -> dict:
    return {
        "state": li.state,
        "found": li.found,
        "rank": li.rank,
        "price": _decimal(li.price),
        "currency": li.currency,
        "price_mismatch": li.price_mismatch,
        "rating": li.rating,
        "reviews_count": li.reviews_count,
        "shopping_url": li.shopping_url,
        "sellers": li.sellers,
        "cheapest_other": _decimal(li.cheapest_other),
        "is_cheapest": li.is_cheapest,
        "competitors": li.competitors,
        "error": li.error,
    }


def google_shopping_summary(org) -> dict:
    """The latest check for the brand, keyed by product URL so the UI can join it."""
    check = ShoppingCheck.objects.filter(organization=org).order_by("-created_at").first()
    if check is None:
        return {"configured": is_configured(), "check": None}
    listings = check.listings.select_related("page")
    return {
        "configured": is_configured(),
        "check": {
            "status": check.status,
            "market": check.market,
            "products_checked": check.products_checked,
            "found_count": check.found_count,
            "undercut_count": check.undercut_count,
            "error": check.error,
            "created_at": check.created_at,
            "finished_at": check.finished_at,
            "listings": {li.page.url: _listing(li) for li in listings},
        },
    }


class GoogleShoppingStartView(APIView):
    """POST runs/s/<slug>/products/google-shopping/ - check the audited products in Google Shopping."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        _run, org, err = org_for(request, slug)
        if err is not None:
            return err
        try:
            check = start_check(org)
        except CheckRefused as refused:
            return Response(
                {"detail": str(refused), "code": refused.code}, status=REFUSAL_STATUS[refused.code]
            )
        return Response({"id": check.id, "status": check.status}, status=status.HTTP_202_ACCEPTED)
