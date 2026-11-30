"""Google Shopping checks: submit search tasks, poll them, submit sellers tasks for the
brand's own listings, poll those. Paid calls (task_post) never run inside a DB
transaction, are never resubmitted, and every state change is a conditional update so
two pollers can't both submit the same paid task."""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal

import requests as http
from django.conf import settings
from django.db import transaction
from django.db.models import Count, F, Q, Sum
from django.utils import timezone

from apps.integrations.services.dataforseo import DataForSEOError, post_live
from apps.signals.mentions.market import Market
from apps.signals.mentions.service import is_configured, org_market
from apps.signals.models import ProductAudit, ShoppingCheck, ShoppingListing

from .match import search_keyword

logger = logging.getLogger(__name__)

SEARCH_POST = "/merchant/google/products/task_post"
SEARCH_GET = "/merchant/google/products/task_get/advanced/{id}"
SELLERS_POST = "/merchant/google/sellers/task_post"
SELLERS_GET = "/merchant/google/sellers/task_get/advanced/{id}"
READY, CREATED = 20000, 20100
IN_QUEUE = {40601, 40602}  # "Task Handed", "Task in Queue"
EXPIRE_AFTER = timedelta(hours=24)
STUCK_SUBMITTING = timedelta(hours=1)
CHECK_EVERY = timedelta(hours=24)
POLL_BATCH = 200
CALL_TIMEOUT = 60
S = ShoppingListing.State
ACTIVE = [S.SEARCHING, S.SUBMITTING_SELLERS, S.SELLERS]
API_ERRORS = (DataForSEOError, http.RequestException, ValueError)


class CheckRefused(Exception):
    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code  # no_audit | not_configured | running | too_soon | budget


def budget_usd() -> Decimal:
    return Decimal(str(getattr(settings, "SHOPPING_CHECKS_DAILY_BUDGET_USD", 5)))


def max_products() -> int:
    return int(getattr(settings, "SHOPPING_CHECK_MAX_PRODUCTS", 20))


def spent_today() -> Decimal:
    start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return ShoppingCheck.objects.filter(created_at__gte=start).aggregate(s=Sum("cost_usd"))["s"] or Decimal(0)


def latest_audit(org) -> ProductAudit | None:
    return (
        ProductAudit.objects.filter(organization=org, status=ProductAudit.Status.DONE, product_count__gt=0)
        .order_by("-created_at")
        .first()
    )


def check_can_start(org) -> ProductAudit:
    """The audit to check, or CheckRefused saying why not now."""
    audit = latest_audit(org)
    if audit is None:
        raise CheckRefused("Audit your product pages first.", "no_audit")
    if not is_configured():
        raise CheckRefused("DataForSEO isn't configured on this server.", "not_configured")
    checks = ShoppingCheck.objects.filter(organization=org)
    if checks.filter(status=ShoppingCheck.Status.RUNNING).exists():
        raise CheckRefused("A Google Shopping check is already running.", "running")
    recent = checks.filter(created_at__gte=timezone.now() - CHECK_EVERY)
    if recent.filter(Q(cost_usd__gt=0) | Q(status=ShoppingCheck.Status.DONE)).exists():
        raise CheckRefused("Google Shopping is checked at most once a day.", "too_soon")
    if spent_today() >= budget_usd():
        raise CheckRefused("Today's Google Shopping budget is used up. Try again tomorrow.", "budget")
    return audit


def _where(market: Market) -> dict:
    return {"location_code": market.location_code, "language_code": market.language_code}


def _task_cost(task: dict) -> Decimal:
    return Decimal(str(task.get("cost") or 0))


def _add_cost(check_id: int, cost: Decimal) -> None:
    if cost:
        ShoppingCheck.objects.filter(pk=check_id).update(cost_usd=F("cost_usd") + cost)


def _create(org, audit: ProductAudit) -> tuple[ShoppingCheck, list[ShoppingListing]]:
    pages = list(audit.pages.exclude(name="").order_by("-score", "url")[: max_products()])
    with transaction.atomic():
        check = ShoppingCheck.objects.create(
            organization=org, audit=audit, market=org_market(org).code, products_checked=len(pages)
        )
        listings = ShoppingListing.objects.bulk_create(
            ShoppingListing(shopping_check=check, page=p, keyword=search_keyword(p.name, org.name))
            for p in pages
        )
    return check, listings


def _submit_searches(check: ShoppingCheck, listings: list[ShoppingListing]) -> None:
    market = org_market(check.organization)
    tasks = [{"keyword": li.keyword, **_where(market), "tag": str(li.id)} for li in listings]
    try:
        body = post_live(SEARCH_POST, tasks, timeout=CALL_TIMEOUT, max_retries=0, check_tasks=False)
    except API_ERRORS as exc:
        logger.warning("google shopping: search submit failed: %s", type(exc).__name__)
        ShoppingListing.objects.filter(shopping_check=check).update(
            state=S.FAILED, error="Couldn't submit the search."
        )
        return
    by_tag = {str((t.get("data") or {}).get("tag")): t for t in body.get("tasks") or []}
    for li in listings:
        task = by_tag.get(str(li.id)) or {}
        if task.get("status_code") == CREATED and task.get("id"):
            ShoppingListing.objects.filter(pk=li.pk).update(search_task_id=str(task["id"])[:64])
        else:
            ShoppingListing.objects.filter(pk=li.pk).update(
                state=S.FAILED, error=str(task.get("status_message") or "Not accepted")[:300]
            )
    _add_cost(check.id, sum((_task_cost(t) for t in body.get("tasks") or []), Decimal(0)))


def finish_ready_checks() -> int:
    """Close running checks whose listings have all finished, with their totals."""
    running = (
        ShoppingCheck.objects.filter(status=ShoppingCheck.Status.RUNNING)
        .annotate(
            active=Count("listings", filter=Q(listings__state__in=ACTIVE)),
            found=Count("listings", filter=Q(listings__found=True)),
            undercut=Count("listings", filter=Q(listings__is_cheapest=False)),
            failed=Count("listings", filter=Q(listings__state__in=[S.FAILED, S.EXPIRED])),
            total=Count("listings"),
        )
        .filter(active=0)
    )
    closed = 0
    for check in running:
        all_failed = check.total > 0 and check.failed == check.total
        ShoppingCheck.objects.filter(pk=check.pk, status=ShoppingCheck.Status.RUNNING).update(
            status=ShoppingCheck.Status.FAILED if all_failed else ShoppingCheck.Status.DONE,
            found_count=check.found,
            undercut_count=check.undercut,
            finished_at=timezone.now(),
            error="No product could be checked." if all_failed else "",
        )
        closed += 1
    return closed


def start_check(org) -> ShoppingCheck:
    """Create the check and submit one search task per product. Call check_can_start first."""
    audit = check_can_start(org)
    check, listings = _create(org, audit)
    if listings:
        _submit_searches(check, listings)
    finish_ready_checks()
    return check
