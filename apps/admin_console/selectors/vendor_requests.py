"""Read models for vendor work requests: what staff see, and the much smaller vendor view."""

from __future__ import annotations

from django.db.models import Count, Q
from django.utils import timezone

from apps.analyzer.models.backlinks import BacklinkProvider

from ..models import VendorActivity, VendorWorkItem, VendorWorkRequest
from ..services import vendor_requests as svc

Review = VendorWorkItem.Review


def _state(req: VendorWorkRequest) -> str:
    if req.status == VendorWorkRequest.Status.OPEN and req.expires_at <= timezone.now():
        return "expired"
    return req.status


def _summary(req: VendorWorkRequest) -> dict:
    return {
        "id": req.id,
        "state": _state(req),
        "message": req.message,
        "due_on": req.due_on,
        "overdue": bool(req.due_on and req.status == "open" and req.due_on < timezone.localdate()),
        "contact_email": req.contact_email,
        "created_by": req.created_by,
        "created_at": req.created_at,
        "expires_at": req.expires_at,
        "first_opened_at": req.first_opened_at,
        "last_opened_at": req.last_opened_at,
        "closed_at": req.closed_at,
        "counts": {
            "total": req.n_total,
            "submitted": req.n_submitted,
            "verified": req.n_verified,
            "approved": req.n_approved,
            "needs_review": req.n_review,
        },
    }


def _with_counts(qs):
    return qs.annotate(
        n_total=Count("items"),
        n_submitted=Count("items", filter=Q(items__vendor_status__in=("published", "cannot_do"))),
        n_verified=Count("items", filter=Q(items__check_status="found")),
        n_approved=Count("items", filter=Q(items__review=Review.APPROVED)),
        n_review=Count(
            "items",
            filter=Q(items__vendor_status__in=("published", "cannot_do"), items__review=Review.PENDING),
        ),
    )


def _order_row(order) -> dict:
    return {
        "id": order.id,
        "domain": order.product.domain,
        "link_type": "follow" if order.product.do_follow else "nofollow",
        "target_url": order.target_url,
        "anchor_text": order.anchor_text,
        "status": order.status,
        "customer_email": order.user_email,
        "created_at": order.created_at,
    }


def vendor_requests(slug: str) -> dict:
    provider = BacklinkProvider.objects.filter(slug=slug).first()
    if provider is None:
        from shared.exceptions import NotFoundError

        raise NotFoundError("No such vendor.")
    reqs = _with_counts(VendorWorkRequest.objects.filter(provider=provider)).order_by("-created_at")[:50]
    return {
        "vendor": {"slug": provider.slug, "name": provider.display_name},
        "contact_email": svc.contact_email(provider),
        "email_configured": svc.email_configured(),
        "requests": [_summary(r) for r in reqs],
        "open_orders": [_order_row(o) for o in svc.open_orders(provider)[:200]],
    }


def _item_staff(item: VendorWorkItem) -> dict:
    return {
        "id": item.id,
        "order": _order_row(item.order),
        "vendor_status": item.vendor_status,
        "live_url": item.live_url,
        "published_on": item.published_on,
        "vendor_note": item.vendor_note,
        "vendor_updated_at": item.vendor_updated_at,
        "check_status": item.check_status,
        "check_detail": item.check_detail,
        "checked_at": item.checked_at,
        "review": item.review,
        "review_note": item.review_note,
        "reviewed_by": item.reviewed_by,
        "reviewed_at": item.reviewed_at,
    }


def request_detail(slug: str, pk: int) -> dict:
    req = _with_counts(VendorWorkRequest.objects.filter(pk=pk, provider__slug=slug)).first()
    if req is None:
        from shared.exceptions import NotFoundError

        raise NotFoundError("No such request for this vendor.")
    items = req.items.select_related("order__product")
    return {**_summary(req), "items": [_item_staff(i) for i in items]}


def _activity_row(a: VendorActivity) -> dict:
    return {
        "id": a.id,
        "at": a.created_at,
        "actor": a.actor,
        "actor_email": a.actor_email,
        "action": a.action,
        "label": a.get_action_display(),
        "request_id": a.request_id,
        "item_id": a.item_id,
        "detail": a.detail,
    }


def activity(slug: str, *, request_id: int | None, page: int, size: int) -> dict:
    qs = VendorActivity.objects.filter(provider__slug=slug)
    if request_id:
        qs = qs.filter(request_id=request_id)
    total = qs.count()
    rows = qs[(page - 1) * size : page * size]
    return {"count": total, "page": page, "page_size": size, "results": [_activity_row(a) for a in rows]}


# ---- what the vendor sees (no prices, no customer identity, no other requests) ---------------


def _item_vendor(item: VendorWorkItem) -> dict:
    return {
        "id": item.id,
        "domain": item.order.product.domain,
        "link_type": "follow" if item.order.product.do_follow else "nofollow",
        "target_url": item.order.target_url,
        "anchor_text": item.order.anchor_text,
        "notes": item.order.notes_for_provider,
        "vendor_status": item.vendor_status,
        "live_url": item.live_url,
        "published_on": item.published_on,
        "vendor_note": item.vendor_note,
        "check_status": item.check_status,
        "check_detail": item.check_detail,
        "review": item.review,
        "review_note": item.review_note if item.review == Review.SENT_BACK else "",
        "locked": item.review == Review.APPROVED,
    }


def vendor_view(req: VendorWorkRequest) -> dict:
    items = req.items.select_related("order__product")
    return {
        "vendor_name": req.provider.display_name,
        "message": req.message,
        "due_on": req.due_on,
        "expires_at": req.expires_at,
        "items": [_item_vendor(i) for i in items],
    }


def vendor_item(item: VendorWorkItem) -> dict:
    item = VendorWorkItem.objects.select_related("order__product").get(pk=item.pk)
    return _item_vendor(item)
