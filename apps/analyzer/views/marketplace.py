"""Backlink marketplace endpoints, all scoped to the caller's brand.

GET  runs/s/<slug>/backlinks/marketplace/                       browse (one row per domain)
GET  runs/s/<slug>/backlinks/marketplace/sites/<domain>/        one site and how AI used it
GET  runs/s/<slug>/backlinks/cited-sites/                       the first-visit popup
POST runs/s/<slug>/backlinks/requests/                          ask for a site we don't sell (free)
DELETE runs/s/<slug>/backlinks/requests/<domain>/               take the request back
GET  runs/s/<slug>/backlinks/marketplace/orders/                the brand's orders
POST runs/s/<slug>/backlinks/marketplace/orders/                place an order, paid in credits
POST runs/s/<slug>/backlinks/marketplace/orders/<id>/cancel/    cancel before work starts
"""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts import credits
from core.auth.identity import resolve_request_email
from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from ..services import backlink_requests, cited_sites, marketplace, marketplace_site
from ._shared import _scoped_run


def _int(params, key: str) -> int | None:
    try:
        raw = params.get(key)
        return int(raw) if raw not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _bool(params, key: str) -> bool | None:
    raw = (params.get(key) or "").lower()
    return {"1": True, "true": True, "yes": True, "0": False, "false": False, "no": False}.get(raw)


def _many(params, key: str) -> tuple[str, ...]:
    """ "India,Brazil" -> ("India", "Brazil"); bounded, since it comes from the address bar."""
    return tuple(v.strip() for v in (params.get(key) or "")[:600].split(",") if v.strip())[:30]


def _filters(params) -> marketplace.Filters:
    sort = params.get("sort") or "authority"
    return marketplace.Filters(
        q=(params.get("q") or "")[:200],
        niches=_many(params, "niche"),
        countries=_many(params, "country"),
        spam=_many(params, "spam"),
        cited_only=bool(_bool(params, "cited")),
        link_type=(params.get("link_type") or "")[:20],
        min_authority=_int(params, "min_authority"),
        max_authority=_int(params, "max_authority"),
        min_traffic=_int(params, "min_traffic"),
        max_credits=_int(params, "max_credits"),
        dofollow=_bool(params, "dofollow"),
        sort=sort if sort in marketplace.SORTS else "authority",
    )


def _cited_domains(run) -> set[str]:
    """Domains AI has cited in this brand's tracked answers (for the badge)."""
    from ..models import PromptCitation

    raw = (
        PromptCitation.objects.filter(
            prompt_result__prompt_track__analysis_run=run,
            prompt_result__prompt_track__deleted_at__isnull=True,
        )
        .exclude(domain="")
        .values_list("domain", flat=True)
        .distinct()
    )
    return {marketplace.bare_domain(d) for d in raw}


class MarketplaceView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        page = _int(request.query_params, "page") or 1
        size = _int(request.query_params, "page_size") or marketplace.PAGE_SIZE
        data = marketplace.browse(
            _filters(request.query_params), page=page, page_size=size, ai_cited=_cited_domains(run)
        )
        data["niches"] = marketplace.niches()
        data["balance"] = credits.balance(marketplace.wallet_email_for(run))
        return Response(data)


class CitedSitesView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        return Response(cited_sites.summary(run))


class BacklinkRequestsView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        # A request is made in a person's name, so it needs a signed-in caller.
        email, err = resolve_request_email(request, require_verified=True)
        if err is not None:
            return err
        try:
            data = backlink_requests.create(run, request.data.get("domain"), requested_by=email)
        except backlink_requests.RequestError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(data, status=status.HTTP_201_CREATED)


class BacklinkRequestView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def delete(self, request, slug, domain):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        # A request is made in a person's name, so it needs a signed-in caller.
        _, err = resolve_request_email(request, require_verified=True)
        if err is not None:
            return err
        try:
            return Response(backlink_requests.cancel(run, domain))
        except backlink_requests.RequestError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)


class MarketplaceSiteView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug, domain):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        data = marketplace_site.site_detail(run, domain, ai_cited=_cited_domains(run))
        if data is None:
            return Response({"detail": "This site isn't for sale."}, status=status.HTTP_404_NOT_FOUND)
        data["balance"] = credits.balance(marketplace.wallet_email_for(run))
        return Response(data)


class MarketplaceOrdersView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        orders = marketplace.brand_orders(run).exclude(credits_charged=0)[:200]
        return Response(
            {
                "orders": [marketplace.order_row(o) for o in orders],
                "balance": credits.balance(marketplace.wallet_email_for(run)),
            }
        )

    def post(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        # Spending credits needs a signed-in caller, whatever the global identity flag says.
        email, err = resolve_request_email(request, require_verified=True)
        if err is not None:
            return err
        try:
            order = marketplace.place_order(
                run,
                product_id=request.data.get("product_id"),
                target_url=request.data.get("target_url") or "",
                anchor_text=request.data.get("anchor_text") or "",
                notes=request.data.get("notes") or "",
                requested_by=email,
            )
        except credits.InsufficientCredits as exc:
            return Response(
                {
                    "detail": "Not enough credits for this order.",
                    "code": "insufficient_credits",
                    "balance": exc.balance,
                    "needed": exc.needed,
                },
                status=status.HTTP_402_PAYMENT_REQUIRED,
            )
        except marketplace.OrderError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(marketplace.order_row(order), status=status.HTTP_201_CREATED)


class MarketplaceOrderCancelView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug, order_id):
        from ..models import BacklinkOrder

        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        _, err = resolve_request_email(request, require_verified=True)
        if err is not None:
            return err
        try:
            order = marketplace.cancel_order(run, order_id)
        except BacklinkOrder.DoesNotExist:
            return Response({"detail": "Order not found."}, status=status.HTTP_404_NOT_FOUND)
        except marketplace.OrderError as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_409_CONFLICT)
        order.refresh_from_db()
        return Response(marketplace.order_row(order))
