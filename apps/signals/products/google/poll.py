"""Collect finished Google Shopping tasks (free) and move each listing on."""

from __future__ import annotations

import logging

from django.utils import timezone

from apps.integrations.services.dataforseo import get_task_result, post_live
from apps.signals.dfs_tasks import API_ERRORS, CREATED, IN_QUEUE, READY, task_cost
from apps.signals.mentions.market import domain_of
from apps.signals.mentions.service import org_market
from apps.signals.models import ShoppingListing

from .match import price_mismatch, read_search, read_sellers
from .service import (
    CALL_TIMEOUT,
    EXPIRE_AFTER,
    POLL_BATCH,
    SEARCH_GET,
    SELLERS_GET,
    SELLERS_POST,
    STUCK_SUBMITTING,
    S,
    _add_cost,
    _where,
    budget_usd,
    finish_ready_checks,
    spent_today,
)

logger = logging.getLogger(__name__)


def _move(listing: ShoppingListing, from_state: str, **fields) -> bool:
    """Conditional update: only one poller wins a transition."""
    return bool(ShoppingListing.objects.filter(pk=listing.pk, state=from_state).update(**fields))


def _fetch(path: str) -> tuple[int | None, dict]:
    try:
        body = get_task_result(path, timeout=CALL_TIMEOUT)
    except API_ERRORS as exc:
        logger.info("google shopping: fetch failed: %s", type(exc).__name__)
        return None, {}
    task = (body.get("tasks") or [{}])[0]
    return task.get("status_code"), body


def _brand(listing: ShoppingListing) -> tuple[str, str]:
    org = listing.shopping_check.organization
    return domain_of(org.url or ""), org.name


def _submit_sellers(listing: ShoppingListing) -> None:
    """One paid sellers task for a listing that is the brand's. Never resubmitted."""
    if not _move(listing, S.SEARCHING, state=S.SUBMITTING_SELLERS):
        return
    if spent_today() >= budget_usd():
        _move(
            listing, S.SUBMITTING_SELLERS, state=S.DONE, error="Other sellers skipped: daily budget reached."
        )
        return
    market = org_market(listing.shopping_check.organization)
    task_body = {**listing.product_ids, **_where(market), "tag": str(listing.id)}
    try:
        body = post_live(SELLERS_POST, [task_body], timeout=CALL_TIMEOUT, max_retries=0, check_tasks=False)
    except API_ERRORS:
        _move(listing, S.SUBMITTING_SELLERS, state=S.DONE, error="Couldn't ask for other sellers.")
        return
    task = (body.get("tasks") or [{}])[0]
    _add_cost(listing.shopping_check_id, task_cost(task))
    if task.get("status_code") == CREATED and task.get("id"):
        _move(listing, S.SUBMITTING_SELLERS, state=S.SELLERS, sellers_task_id=str(task["id"])[:64])
    else:
        _move(listing, S.SUBMITTING_SELLERS, state=S.DONE, error="Other sellers unavailable.")


def _apply_search(listing: ShoppingListing, body: dict) -> None:
    domain, name = _brand(listing)
    res = read_search(body, domain=domain, brand_name=name)
    page = listing.page
    mismatch = price_mismatch(res.price, res.currency, page.price, page.currency)
    ShoppingListing.objects.filter(pk=listing.pk, state=S.SEARCHING).update(
        found=res.found,
        rank=res.rank,
        price=res.price,
        currency=res.currency,
        price_mismatch=mismatch,
        rating=res.rating,
        reviews_count=res.reviews_count,
        shopping_url=res.shopping_url,
        product_ids=res.product_ids,
        competitors=res.competitors,
    )
    if res.found and res.product_ids:
        listing.refresh_from_db()
        _submit_sellers(listing)
    else:
        _move(listing, S.SEARCHING, state=S.DONE)


def _apply_sellers(listing: ShoppingListing, body: dict) -> None:
    domain, name = _brand(listing)
    res = read_sellers(
        body, domain=domain, brand_name=name, our_price=listing.price, currency=listing.currency
    )
    _move(
        listing,
        S.SELLERS,
        state=S.DONE,
        sellers=res.sellers,
        cheapest_other=res.cheapest_other,
        is_cheapest=res.is_cheapest,
    )


def _poll_one(listing: ShoppingListing, task_id: str, path: str, apply) -> None:
    status, body = _fetch(path.format(id=task_id))
    if status == READY:
        apply(listing, body)
    elif status in IN_QUEUE or status is None:
        if listing.created_at < timezone.now() - EXPIRE_AFTER:
            _move(
                listing, listing.state, state=S.EXPIRED, error="Google Shopping didn't answer within a day."
            )
    else:
        failed = S.FAILED if listing.state == S.SEARCHING else S.DONE
        _move(listing, listing.state, state=failed, error=f"Task failed ({status}).")


def _release_stuck() -> None:
    """A poller that died mid-submit leaves 'submitting'; finish without sellers, never resubmit."""
    cutoff = timezone.now() - STUCK_SUBMITTING
    ShoppingListing.objects.filter(state=S.SUBMITTING_SELLERS, updated_at__lt=cutoff).update(
        state=S.DONE, error="Other sellers unknown (interrupted)."
    )


def poll() -> int:
    """One pass: collect ready searches and sellers, then close finished checks."""
    _release_stuck()
    pending = ShoppingListing.objects.select_related("shopping_check__organization", "page").filter(
        state__in=[S.SEARCHING, S.SELLERS]
    )
    seen = 0
    for listing in pending.order_by("created_at")[:POLL_BATCH]:
        seen += 1
        if listing.state == S.SEARCHING and listing.search_task_id:
            _poll_one(listing, listing.search_task_id, SEARCH_GET, _apply_search)
        elif listing.state == S.SELLERS and listing.sellers_task_id:
            _poll_one(listing, listing.sellers_task_id, SELLERS_GET, _apply_sellers)
    finish_ready_checks()
    return seen
