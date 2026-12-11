"""Vendor work requests: create, share by private link, vendor updates, link checks, staff review.

Security model
- The vendor has no account. A request is reached only through a long random secret in its
  link; we store sha256(secret), so a database leak doesn't expose working links.
- A link only ever reads or changes the rows of its own request, and stops working when the
  request expires, is closed, is cancelled or gets a new link.
- Orders change only when a staff member approves a row, never on the vendor's word alone.
- Every step is written to ``VendorActivity`` (insert-only).
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import threading
from dataclasses import dataclass
from datetime import date, timedelta
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.utils import timezone

from apps.analyzer.models.backlinks import BacklinkOrder, BacklinkProvider
from shared.exceptions import NotFoundError, ValidationError

from ..models import VendorActivity, VendorContact, VendorWorkItem, VendorWorkRequest

logger = logging.getLogger(__name__)

LINK_TTL_DAYS = 30
MAX_ITEMS = 100
OPEN_ORDER_STATUSES = (BacklinkOrder.Status.QUEUED, BacklinkOrder.Status.IN_PROGRESS)
DONE_ORDER_STATUSES = (BacklinkOrder.Status.REFUNDED, BacklinkOrder.Status.CANCELLED)
REOPEN_LOG_GAP = timedelta(hours=1)
FETCH_TIMEOUT = (5, 15)
MAX_PAGE_BYTES = 3 * 1024 * 1024
NOFOLLOW_RELS = {"nofollow", "sponsored", "ugc"}

Activity = VendorActivity.Action
Review = VendorWorkItem.Review
VStatus = VendorWorkItem.VendorStatus
Check = VendorWorkItem.CheckStatus


# ---- helpers -------------------------------------------------------------------------------


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def request_link(token: str) -> str:
    # After "#": browsers never send the fragment to any server, so the secret stays out of
    # web-server logs, analytics and referrers.
    return f"{settings.FRONTEND_BASE_URL}/vendor-request#{token}"


def email_configured() -> bool:
    """False when real email can't go out (production without a Resend key)."""
    backend = getattr(settings, "EMAIL_BACKEND", "")
    if backend.endswith("ResendEmailBackend"):
        return bool(getattr(settings, "RESEND_API_KEY", ""))
    return bool(backend)


def _ip(http_request) -> str | None:
    if http_request is None:
        return None
    from .audit import client_ip

    return client_ip(http_request)


def log(
    provider_id: int,
    action: str,
    *,
    actor: str,
    actor_email: str = "",
    req=None,
    item=None,
    detail=None,
    http_request=None,
) -> None:
    VendorActivity.objects.create(
        provider_id=provider_id,
        request=req,
        item=item,
        actor=actor,
        actor_email=(actor_email or "")[:254],
        action=action,
        detail=detail or {},
        ip_address=_ip(http_request),
    )


def _bare_host(url_or_host: str) -> str:
    host = urlparse(url_or_host).hostname if "//" in url_or_host else url_or_host
    return (host or "").lower().strip(".").removeprefix("www.")


def on_domain(url: str, domain: str) -> bool:
    host, want = _bare_host(url), _bare_host(domain)
    return bool(host) and (host == want or host.endswith("." + want))


def _provider(slug: str) -> BacklinkProvider:
    provider = BacklinkProvider.objects.filter(slug=slug).first()
    if provider is None:
        raise NotFoundError("No such vendor.")
    return provider


# ---- staff side ----------------------------------------------------------------------------


def contact_email(provider: BacklinkProvider) -> str:
    contact = VendorContact.objects.filter(provider=provider).first()
    return contact.email if contact else ""


def set_contact(slug: str, email: str, *, actor: str, http_request=None) -> str:
    provider = _provider(slug)
    old = contact_email(provider)
    VendorContact.objects.update_or_create(provider=provider, defaults={"email": email, "updated_by": actor})
    if old != email:
        log(
            provider.id,
            Activity.CONTACT_CHANGED,
            actor="staff",
            actor_email=actor,
            detail={"from": old, "to": email},
            http_request=http_request,
        )
    return email


def open_orders(provider: BacklinkProvider):
    """Orders waiting on this vendor that aren't already in an open request."""
    busy = (
        VendorWorkItem.objects.filter(
            request__provider=provider,
            request__status=VendorWorkRequest.Status.OPEN,
            request__expires_at__gt=timezone.now(),
        )
        .exclude(review=Review.APPROVED)
        .values_list("order_id", flat=True)
    )
    return (
        BacklinkOrder.objects.filter(provider=provider, status__in=OPEN_ORDER_STATUSES)
        .exclude(id__in=busy)
        .select_related("product")
        .order_by("created_at")
    )


@dataclass
class Shared:
    request: VendorWorkRequest
    link: str
    emailed: bool | None  # None = staff chose not to email


def _email(req: VendorWorkRequest, link: str, actor: str, http_request) -> bool:
    if not req.contact_email:
        return False
    try:
        sent = send_mail(
            f"Signalor: please add the live links for {req.items.count()} order(s)",
            (
                f"Hi {req.provider.display_name},\n\n"
                + (f"{req.message}\n\n" if req.message else "")
                + "Please open this page and add the live article link for each order:\n"
                + f"{link}\n\n"
                + (f"Due by {req.due_on:%d %b %Y}. " if req.due_on else "")
                + f"The link works until {req.expires_at:%d %b %Y}. Don't share it outside your team.\n\n"
                + "Thanks,\nSignalor"
            ),
            None,
            [req.contact_email],
        )
    except Exception:  # noqa: BLE001 - staff still get the link to copy
        logger.warning("Vendor request email failed for request %s", req.pk, exc_info=True)
        sent = 0
    ok = bool(sent)
    log(
        req.provider_id,
        Activity.EMAIL_SENT if ok else Activity.EMAIL_FAILED,
        actor="system",
        actor_email=actor,
        req=req,
        detail={"to": req.contact_email}
        if ok
        else {
            "to": req.contact_email,
            "reason": "Email isn't set up" if not email_configured() else "Sending failed",
        },
        http_request=http_request,
    )
    return ok


def create_request(slug: str, data: dict, *, actor: str, http_request=None) -> Shared:
    provider = _provider(slug)
    order_ids = list(dict.fromkeys(data["order_ids"]))
    if not order_ids or len(order_ids) > MAX_ITEMS:
        raise ValidationError(f"Pick between 1 and {MAX_ITEMS} orders.")
    orders = list(open_orders(provider).filter(id__in=order_ids))
    if len(orders) != len(order_ids):
        raise ValidationError("Some orders aren't open with this vendor, or are already in an open request.")
    token = secrets.token_urlsafe(32)
    with transaction.atomic():
        req = VendorWorkRequest.objects.create(
            provider=provider,
            token_hash=hash_token(token),
            message=data.get("message", ""),
            due_on=data.get("due_on"),
            contact_email=data.get("contact_email") or contact_email(provider),
            created_by=actor,
            expires_at=timezone.now() + timedelta(days=LINK_TTL_DAYS),
        )
        VendorWorkItem.objects.bulk_create([VendorWorkItem(request=req, order=o) for o in orders])
        log(
            provider.id,
            Activity.REQUEST_SENT,
            actor="staff",
            actor_email=actor,
            req=req,
            detail={"orders": len(orders)},
            http_request=http_request,
        )
    link = request_link(token)
    emailed = _email(req, link, actor, http_request) if data.get("send_email") else None
    return Shared(req, link, emailed)


def _staff_request(slug: str, pk: int) -> VendorWorkRequest:
    req = VendorWorkRequest.objects.select_related("provider").filter(pk=pk, provider__slug=slug).first()
    if req is None:
        raise NotFoundError("No such request for this vendor.")
    return req


def new_link(slug: str, pk: int, *, send_email: bool, actor: str, http_request=None) -> Shared:
    """A fresh secret (the old link stops working) and a fresh 30 days."""
    req = _staff_request(slug, pk)
    if req.status != VendorWorkRequest.Status.OPEN:
        raise ValidationError("This request is closed.")
    token = secrets.token_urlsafe(32)
    req.token_hash = hash_token(token)
    req.expires_at = timezone.now() + timedelta(days=LINK_TTL_DAYS)
    req.save(update_fields=["token_hash", "expires_at", "updated_at"])
    log(
        req.provider_id,
        Activity.NEW_LINK,
        actor="staff",
        actor_email=actor,
        req=req,
        http_request=http_request,
    )
    link = request_link(token)
    return Shared(req, link, _email(req, link, actor, http_request) if send_email else None)


def cancel_request(slug: str, pk: int, *, actor: str, http_request=None) -> VendorWorkRequest:
    req = _staff_request(slug, pk)
    if req.status != VendorWorkRequest.Status.OPEN:
        raise ValidationError("This request is already closed.")
    req.status = VendorWorkRequest.Status.CANCELLED
    req.closed_at = timezone.now()
    req.save(update_fields=["status", "closed_at", "updated_at"])
    log(
        req.provider_id,
        Activity.REQUEST_CANCELLED,
        actor="staff",
        actor_email=actor,
        req=req,
        http_request=http_request,
    )
    return req


def _maybe_close(req: VendorWorkRequest, actor: str) -> None:
    if req.items.exclude(review=Review.APPROVED).exists():
        return
    req.status = VendorWorkRequest.Status.CLOSED
    req.closed_at = timezone.now()
    req.save(update_fields=["status", "closed_at", "updated_at"])
    log(
        req.provider_id,
        Activity.REQUEST_CLOSED,
        actor="system",
        actor_email=actor,
        req=req,
        detail={"reason": "Every row approved"},
    )


def _deliver(item: VendorWorkItem) -> bool:
    """Approving a published row delivers its order (unless it was cancelled or refunded)."""
    order = item.order
    if item.vendor_status != VStatus.PUBLISHED or order.status in DONE_ORDER_STATUSES:
        return False
    order.proof_url = item.live_url
    order.status = BacklinkOrder.Status.DELIVERED
    if order.delivered_at is None:
        order.delivered_at = timezone.now()
    order.save(update_fields=["proof_url", "status", "delivered_at"])
    return True


def review_item(
    slug: str, pk: int, item_id: int, *, decision: str, note: str, actor: str, http_request=None
) -> VendorWorkItem:
    req = _staff_request(slug, pk)
    if req.status != VendorWorkRequest.Status.OPEN:
        raise ValidationError("This request is closed.")
    item = req.items.select_related("order").filter(pk=item_id).first()
    if item is None:
        raise NotFoundError("No such row in this request.")
    if item.review == Review.APPROVED:
        raise ValidationError("This row is already approved.")
    if decision == "approve" and item.vendor_status not in (VStatus.PUBLISHED, VStatus.CANNOT_DO):
        raise ValidationError("The vendor hasn't marked this row published or can't-do yet.")
    if decision == "send_back" and not note:
        raise ValidationError("Tell the vendor what to fix.")
    with transaction.atomic():
        item.review = Review.APPROVED if decision == "approve" else Review.SENT_BACK
        item.review_note = note
        item.reviewed_by = actor
        item.reviewed_at = timezone.now()
        item.save(update_fields=["review", "review_note", "reviewed_by", "reviewed_at"])
        delivered = _deliver(item) if decision == "approve" else False
        log(
            req.provider_id,
            Activity.ITEM_APPROVED if decision == "approve" else Activity.ITEM_SENT_BACK,
            actor="staff",
            actor_email=actor,
            req=req,
            item=item,
            detail={
                "order": item.order_id,
                "note": note,
                "order_delivered": delivered,
                "link_check": item.check_status,
            },
            http_request=http_request,
        )
        if decision == "approve":
            _maybe_close(req, actor)
    return item


# ---- vendor side (private link) -----------------------------------------------------------


def request_for_token(token: str) -> VendorWorkRequest:
    """The open, unexpired request behind a link, or one generic not-found for everything else."""
    req = None
    if token and len(token) <= 128:
        req = (
            VendorWorkRequest.objects.select_related("provider").filter(token_hash=hash_token(token)).first()
        )
    if req is None or req.status != VendorWorkRequest.Status.OPEN or req.expires_at <= timezone.now():
        raise NotFoundError("This link has expired or was cancelled. Ask Signalor for a new one.")
    return req


def record_open(req: VendorWorkRequest, http_request) -> None:
    now = timezone.now()
    if req.last_opened_at is None or now - req.last_opened_at >= REOPEN_LOG_GAP:
        log(
            req.provider_id,
            Activity.LINK_OPENED,
            actor="vendor",
            req=req,
            detail={"first": req.first_opened_at is None},
            http_request=http_request,
        )
    req.first_opened_at = req.first_opened_at or now
    req.last_opened_at = now
    req.save(update_fields=["first_opened_at", "last_opened_at"])


TRACKED_FIELDS = ("vendor_status", "live_url", "published_on", "vendor_note")


def _validate_vendor_row(item: VendorWorkItem, data: dict) -> None:
    status, url = data["vendor_status"], data.get("live_url", "")
    if url and not on_domain(url, item.order.product.domain):
        raise ValidationError(f"Use a page on {item.order.product.domain}.")
    if status == VStatus.PUBLISHED and not url:
        raise ValidationError("Add the live article link before marking it published.")
    if status == VStatus.CANNOT_DO and not data.get("vendor_note"):
        raise ValidationError("Add a short note saying why it can't be done.")
    published = data.get("published_on")
    if published and published > date.today() + timedelta(days=1):
        raise ValidationError("The publish date can't be in the future.")


def vendor_update(req: VendorWorkRequest, item_id: int, data: dict, http_request=None) -> VendorWorkItem:
    item = req.items.select_related("order__product").filter(pk=item_id).first()
    if item is None:
        raise NotFoundError("No such row in this request.")
    if item.review == Review.APPROVED:
        raise ValidationError("This row is already approved and can't be changed.")
    _validate_vendor_row(item, data)
    changes = {}
    for field in TRACKED_FIELDS:
        new = data.get(field) or ("" if field != "published_on" else None)
        old = getattr(item, field)
        if new != old:
            changes[field] = {"from": str(old or ""), "to": str(new or "")}
            setattr(item, field, new)
    if not changes:
        return item
    url_changed = "live_url" in changes
    if url_changed:
        item.check_status = Check.CHECKING if item.live_url else Check.NOT_CHECKED
        item.check_detail = ""
    if item.review == Review.SENT_BACK:
        item.review = Review.PENDING  # the vendor answered; back to staff
    item.vendor_updated_at = timezone.now()
    item.save()
    log(
        req.provider_id,
        Activity.ITEM_UPDATED,
        actor="vendor",
        req=req,
        item=item,
        detail={"order": item.order_id, "changes": changes},
        http_request=http_request,
    )
    if url_changed and item.live_url:
        start_check(item.pk)
    return item


# ---- link check ----------------------------------------------------------------------------


class _Anchors(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links: list[tuple[str, set[str]]] = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        a = dict(attrs)
        if a.get("href"):
            self.links.append((a["href"], set((a.get("rel") or "").lower().split())))


def _norm(url: str) -> str:
    p = urlparse(url.strip())
    return f"{(p.hostname or '').lower().removeprefix('www.')}{p.path.rstrip('/')}"


def find_link(html: str, page_url: str, target_url: str) -> set[str] | None:
    """The rel values of the first link to ``target_url`` on the page, or None if there isn't one."""
    parser = _Anchors()
    parser.feed(html)
    want = _norm(target_url)
    for href, rel in parser.links:
        if _norm(urljoin(page_url, href)) == want:
            return rel
    return None


def _fetch(url: str) -> str:
    from apps.analyzer.url_guard import guarded_session

    with guarded_session().get(
        url, timeout=FETCH_TIMEOUT, stream=True, headers={"User-Agent": "SignalorLinkCheck/1.0"}
    ) as res:
        if res.status_code >= 400:
            raise ValueError(f"The page returned HTTP {res.status_code}.")
        body = res.raw.read(MAX_PAGE_BYTES, decode_content=True) or b""
        return body.decode(res.encoding or "utf-8", errors="replace")


def judge(item: VendorWorkItem, html: str) -> tuple[str, str]:
    order = item.order
    rel = find_link(html, item.live_url, order.target_url)
    if rel is None:
        return Check.NOT_FOUND, f"No link to {order.target_url} on that page."
    nofollow = bool(rel & NOFOLLOW_RELS)
    kind = ", ".join(sorted(rel & NOFOLLOW_RELS)) if nofollow else "follow"
    if order.product.do_follow and nofollow:
        return Check.WRONG_REL, f"Link found, but it's {kind}; the order is a follow link."
    return Check.FOUND, f"{kind.capitalize()} link to the customer's page found."


def check_item(item_id: int) -> None:
    item = VendorWorkItem.objects.select_related("order__product", "request").filter(pk=item_id).first()
    if item is None or not item.live_url:
        return
    url = item.live_url
    try:
        status, detail = judge(item, _fetch(url))
    except Exception as exc:  # noqa: BLE001 - any fetch failure is a result, not a crash
        status, detail = (
            Check.ERROR,
            (str(exc) if isinstance(exc, ValueError) else "Couldn't open the page.")[:300],
        )
    # Only store the result if the vendor hasn't changed the link meanwhile.
    updated = VendorWorkItem.objects.filter(pk=item_id, live_url=url).update(
        check_status=status, check_detail=detail[:300], checked_at=timezone.now()
    )
    if updated:
        log(
            item.request.provider_id,
            Activity.LINK_CHECKED,
            actor="system",
            req=item.request,
            item=item,
            detail={"order": item.order_id, "result": status, "detail": detail[:300]},
        )


def start_check(item_id: int) -> None:
    """Check in the background once the vendor's save is committed."""

    def run():
        try:
            check_item(item_id)
        except Exception:  # noqa: BLE001
            logger.exception("Vendor link check crashed for item %s", item_id)

    transaction.on_commit(lambda: threading.Thread(target=run, name="vendor-link-check", daemon=True).start())
