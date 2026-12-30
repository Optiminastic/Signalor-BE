"""Sites customers asked us to get them a backlink on, for staff."""

from __future__ import annotations

from django.db.models import Q, QuerySet

from apps.analyzer.models import BacklinkRequest
from apps.analyzer.services.marketplace import offers_for


def new_count() -> int:
    """Requests nobody has picked up yet (the sidebar badge)."""
    return BacklinkRequest.objects.filter(status=BacklinkRequest.Status.NEW).count()


def filtered(params) -> QuerySet:
    qs = BacklinkRequest.objects.select_related("organization")
    status = params.get("status", "")
    if status in BacklinkRequest.Status.values:
        qs = qs.filter(status=status)
    q = (params.get("q", "") or "").strip()[:200]
    if q:
        qs = qs.filter(
            Q(domain__icontains=q) | Q(organization__name__icontains=q) | Q(requested_by__icontains=q)
        )
    return qs.order_by("-created_at", "-id")


def row(item: BacklinkRequest, *, listed: bool) -> dict:
    return {
        "id": item.id,
        "created_at": item.created_at,
        "domain": item.domain,
        "brand": item.organization.name,
        "brand_url": item.organization.url,
        "requested_by": item.requested_by,
        "prompts": item.prompts,
        "status": item.status,
        # For sale in the marketplace now, so the customer already sees a price.
        "listed": listed,
    }


def list_requests(params, *, page: int, page_size: int) -> dict:
    qs = filtered(params)
    start = (page - 1) * page_size
    items = list(qs[start : start + page_size])
    listed = offers_for([i.domain for i in items])
    return {
        "results": [row(i, listed=i.domain in listed) for i in items],
        "count": qs.count(),
        "page": page,
        "page_size": page_size,
        "statuses": [{"value": v, "label": label} for v, label in BacklinkRequest.Status.choices],
        "new": new_count(),
    }
