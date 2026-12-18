"""Staff send a customer's backlink order to an API vendor (FatJoe, Budget Links).

Orders never reach a vendor on their own: every order waits in the admin panel and
goes out only when staff click "Send to vendor". The send is claimed under a row lock
before the vendor's API is called, so a double click or two staff can't buy the same
link twice. If the call fails or times out the outcome is unknown, and the order is
held (never retried) until staff record what the vendor did.
"""

from __future__ import annotations

import logging

from django.db import transaction
from django.utils import timezone

from apps.analyzer.models.backlinks import BacklinkOrder
from shared.exceptions import NotFoundError, ValidationError

from . import audit
from .backlink_catalog import has_integration

logger = logging.getLogger(__name__)

UNCLEAR = (
    "The vendor didn't confirm this order (error or timeout). Check with the vendor before "
    "doing anything: record their order id if it went through, or mark it not placed."
)
WAITING = (BacklinkOrder.Status.QUEUED,)
_PLACED = {BacklinkOrder.Status.QUEUED, BacklinkOrder.Status.IN_PROGRESS, BacklinkOrder.Status.DELIVERED}


def send_state(order: BacklinkOrder) -> str:
    """ready: can be sent · unclear: a send's outcome is unknown · sent: the vendor has it."""
    if order.provider_order_id:
        return "sent"
    return "unclear" if order.vendor_send_started_at else "ready"


def waiting_orders(slug: str) -> list[dict]:
    """An API vendor's orders that staff haven't sent yet, or whose send is unclear."""
    if not has_integration(slug):
        return []
    orders = (
        BacklinkOrder.objects.filter(provider__slug=slug, status__in=WAITING, provider_order_id="")
        .select_related("product")
        .order_by("created_at")[:200]
    )
    return [
        {
            "id": o.id,
            "domain": o.product.domain,
            "target_url": o.target_url,
            "anchor_text": o.anchor_text,
            "credits": o.credits_charged,
            "created_at": o.created_at,
            "state": send_state(o),
            "problem": o.error_message if send_state(o) == "unclear" else "",
        }
        for o in orders
    ]


def _order(slug: str, order_id: int) -> BacklinkOrder:
    order = (
        BacklinkOrder.objects.select_for_update()
        .select_related("provider", "product")
        .filter(id=order_id, provider__slug=slug)
        .first()
    )
    if order is None:
        raise NotFoundError("No such order for this vendor.")
    return order


def _claim(slug: str, order_id: int) -> BacklinkOrder:
    with transaction.atomic():
        order = _order(slug, order_id)
        if order.status not in WAITING or order.provider_order_id:
            raise ValidationError("This order has already been sent or closed.")
        if order.vendor_send_started_at:
            raise ValidationError("A send for this order is unclear. Record what the vendor did first.")
        order.vendor_send_started_at = timezone.now()
        order.error_message = ""
        order.save(update_fields=["vendor_send_started_at", "error_message"])
        return order


def _result_status(raw: str) -> str:
    return raw if raw in _PLACED else BacklinkOrder.Status.IN_PROGRESS


def send_order(slug: str, order_id: int, *, actor: str, request=None) -> dict:
    """Send one waiting order through the vendor's API, exactly once."""
    from apps.integrations.services.backlink_providers import get_client

    if not has_integration(slug):
        raise ValidationError("This vendor has no API. Send its orders with a work request.")
    order = _claim(slug, order_id)
    try:
        result = get_client(slug).place_order(
            sku=order.product.sku,
            target_url=order.target_url,
            anchor_text=order.anchor_text,
            notes=order.notes_for_provider,
        )
    except Exception:  # noqa: BLE001 - any failure leaves the outcome unknown
        logger.exception("Sending backlink order %s to %s failed", order.id, slug)
        result = None
    if result is None or not result.provider_order_id:
        order.error_message = (result.error_message if result and result.error_message else "") or UNCLEAR
        order.save(update_fields=["error_message"])
        audit.record(
            actor_email=actor,
            action="backlink_order_send_unclear",
            target=f"order:{order.id}",
            detail={"vendor": slug},
            request=request,
        )
        return {"id": order.id, "state": "unclear", "problem": order.error_message}
    order.provider_order_id = result.provider_order_id[:120]
    order.status = _result_status(result.status)
    order.ordered_at = timezone.now()
    order.save(update_fields=["provider_order_id", "status", "ordered_at"])
    audit.record(
        actor_email=actor,
        action="backlink_order_sent",
        target=f"order:{order.id}",
        detail={"vendor": slug, "provider_order_id": order.provider_order_id},
        request=request,
    )
    return {"id": order.id, "state": "sent", "provider_order_id": order.provider_order_id}


def record_outcome(
    slug: str, order_id: int, *, provider_order_id: str, not_placed: bool, actor: str, request=None
) -> dict:
    """After an unclear send: staff checked with the vendor and record what happened."""
    provider_order_id = (provider_order_id or "").strip()[:120]
    if bool(provider_order_id) == bool(not_placed):
        raise ValidationError("Give the vendor's order id, or say it wasn't placed.")
    with transaction.atomic():
        order = _order(slug, order_id)
        if send_state(order) != "unclear":
            raise ValidationError("This order isn't waiting on an unclear send.")
        if provider_order_id:
            order.provider_order_id = provider_order_id
            order.status = BacklinkOrder.Status.IN_PROGRESS
            order.ordered_at = timezone.now()
        else:
            order.vendor_send_started_at = None
        order.error_message = ""
        order.save(
            update_fields=[
                "provider_order_id",
                "status",
                "ordered_at",
                "vendor_send_started_at",
                "error_message",
            ]
        )
    audit.record(
        actor_email=actor,
        action="backlink_order_send_resolved",
        target=f"order:{order.id}",
        detail={"vendor": slug, "placed": bool(provider_order_id)},
        request=request,
    )
    return {"id": order.id, "state": send_state(order)}
