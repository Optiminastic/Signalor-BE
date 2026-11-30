"""Reviews refresh: find the brand's Google listing (only when its website is the brand's
domain), submit Google and Trustpilot review tasks, then poll and store the results.
Paid calls never run inside a DB transaction and are never resubmitted."""

from __future__ import annotations

import logging
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.db.models import F, Q, Sum
from django.utils import timezone

from apps.analyzer._thread_safety import run_in_background_with_status
from apps.integrations.services.dataforseo import get_task_result, post_live
from apps.signals.dfs_tasks import API_ERRORS, CREATED, IN_QUEUE, NO_RESULTS, READY, body_cost, first_task
from apps.signals.mentions.market import domain_of
from apps.signals.mentions.service import is_configured, org_market
from apps.signals.models import Review, ReviewRefresh, ReviewSnapshot, ReviewSource

from . import stats
from .parse import match_listing, read_google, read_trustpilot

logger = logging.getLogger(__name__)

INFO_LIVE = "/business_data/google/my_business_info/live"
TASKS = {
    ReviewSource.Kind.GOOGLE: (
        "/business_data/google/reviews/task_post",
        "/business_data/google/reviews/task_get/{id}",
    ),
    ReviewSource.Kind.TRUSTPILOT: (
        "/business_data/trustpilot/reviews/task_post",
        "/business_data/trustpilot/reviews/task_get/{id}",
    ),
}
GOOGLE_DEPTH = 50
TRUSTPILOT_DEPTH = 40
REFRESH_EVERY = timedelta(hours=24)
EXPIRE_AFTER = timedelta(hours=24)
STUCK_UNSUBMITTED = timedelta(hours=1)
CALL_TIMEOUT = 60
NO_GOOGLE = "No Google Business listing found for your domain."
GOOGLE_LOOKUP_FAILED = (
    "Couldn't look up your Google listing right now. It will be tried again on the next refresh."
)
SNAP = ReviewSnapshot.Status


class RefreshRefused(Exception):
    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code  # not_configured | running | too_soon | budget


def budget_usd() -> Decimal:
    return Decimal(str(getattr(settings, "REVIEWS_DAILY_BUDGET_USD", 2)))


def spent_today() -> Decimal:
    start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    return ReviewRefresh.objects.filter(created_at__gte=start).aggregate(s=Sum("cost_usd"))["s"] or Decimal(0)


def _add_cost(refresh_id: int, cost: Decimal) -> None:
    if cost:
        ReviewRefresh.objects.filter(pk=refresh_id).update(cost_usd=F("cost_usd") + cost)


def check_can_start(org) -> None:
    if not is_configured():
        raise RefreshRefused("DataForSEO isn't configured on this server.", "not_configured")
    refreshes = ReviewRefresh.objects.filter(organization=org)
    if refreshes.filter(status=ReviewRefresh.Status.RUNNING).exists():
        raise RefreshRefused("Reviews are already refreshing.", "running")
    recent = refreshes.filter(created_at__gte=timezone.now() - REFRESH_EVERY)
    if recent.filter(Q(cost_usd__gt=0) | Q(status=ReviewRefresh.Status.DONE)).exists():
        raise RefreshRefused("Reviews refresh at most once a day.", "too_soon")
    if spent_today() >= budget_usd():
        raise RefreshRefused("Today's reviews budget is used up. Try again tomorrow.", "budget")


def _lookup_listing(org, refresh: ReviewRefresh) -> tuple[ReviewSource | None, str]:
    """One paid live lookup. Returns (source, note): an error is never reported as
    "not found" (2026-11-30: an out-of-credit account produced a false "not found")."""
    market = org_market(org)
    query = {
        "keyword": org.name,
        "location_code": market.location_code,
        "language_code": market.language_code,
    }
    try:
        body = post_live(INFO_LIVE, [query], timeout=CALL_TIMEOUT, max_retries=0, check_tasks=False)
    except API_ERRORS:
        return None, GOOGLE_LOOKUP_FAILED
    _add_cost(refresh.id, body_cost(body))
    status = first_task(body).get("status_code")
    if status in NO_RESULTS:
        return None, NO_GOOGLE
    if status != READY:
        return None, GOOGLE_LOOKUP_FAILED
    listing = match_listing(body, domain_of(org.url or ""))
    if listing is None:
        return None, NO_GOOGLE
    source = ReviewSource.objects.create(
        organization=org,
        kind=ReviewSource.Kind.GOOGLE,
        external_id=listing.cid,
        name=listing.name,
        url=listing.url,
    )
    return source, ""


def _google_source(org, refresh: ReviewRefresh) -> tuple[ReviewSource | None, str]:
    """The stored Google listing, or one looked up now."""
    source = ReviewSource.objects.filter(organization=org, kind=ReviewSource.Kind.GOOGLE).first()
    return (source, "") if source is not None else _lookup_listing(org, refresh)


def _trustpilot_source(org) -> ReviewSource | None:
    domain = domain_of(org.url or "")
    if not domain:
        return None
    source, _ = ReviewSource.objects.get_or_create(
        organization=org,
        kind=ReviewSource.Kind.TRUSTPILOT,
        defaults={
            "external_id": domain,
            "name": domain,
            "url": f"https://www.trustpilot.com/review/{domain}",
        },
    )
    return source


def _task_body(source: ReviewSource, org, tag: str) -> dict:
    if source.kind == ReviewSource.Kind.GOOGLE:
        market = org_market(org)
        return {
            "cid": source.external_id,
            "location_code": market.location_code,
            "language_code": market.language_code,
            "depth": GOOGLE_DEPTH,
            "sort_by": "newest",
            "tag": tag,
        }
    return {"domain": source.external_id, "depth": TRUSTPILOT_DEPTH, "sort_by": "recency", "tag": tag}


def _submit(snapshot: ReviewSnapshot, org) -> None:
    if spent_today() >= budget_usd():
        ReviewSnapshot.objects.filter(pk=snapshot.pk).update(
            status=SNAP.FAILED, error="Skipped: daily budget reached."
        )
        return
    post_path, _ = TASKS[snapshot.source.kind]
    try:
        body = post_live(
            post_path,
            [_task_body(snapshot.source, org, str(snapshot.id))],
            timeout=CALL_TIMEOUT,
            max_retries=0,
            check_tasks=False,
        )
    except API_ERRORS:
        ReviewSnapshot.objects.filter(pk=snapshot.pk).update(
            status=SNAP.FAILED, error="Couldn't ask for reviews."
        )
        return
    task = first_task(body)
    _add_cost(snapshot.refresh_id, body_cost(body))
    if task.get("status_code") == CREATED and task.get("id"):
        ReviewSnapshot.objects.filter(pk=snapshot.pk).update(task_id=str(task["id"])[:64])
    else:
        ReviewSnapshot.objects.filter(pk=snapshot.pk).update(
            status=SNAP.FAILED, error=str(task.get("status_message") or "Not accepted")[:300]
        )


def run_refresh(refresh_id: int) -> None:
    """Look up sources and submit one review task per source."""
    refresh = ReviewRefresh.objects.select_related("organization").get(pk=refresh_id)
    org = refresh.organization
    google, note = _google_source(org, refresh)
    sources = [s for s in (google, _trustpilot_source(org)) if s is not None]
    if note:
        ReviewRefresh.objects.filter(pk=refresh.pk).update(notes=[note])
    snapshots = [ReviewSnapshot.objects.create(refresh=refresh, source=s) for s in sources]
    for snapshot in snapshots:
        _submit(snapshot, org)
    finish_ready_refreshes()


def start_refresh(org, *, background: bool = True) -> ReviewRefresh:
    """Create the refresh and run it (in the background from the API). Call check_can_start first."""
    refresh = ReviewRefresh.objects.create(organization=org)
    if not background:
        run_refresh(refresh.id)
        return refresh
    run_in_background_with_status(
        model_cls=ReviewRefresh,
        instance_id=refresh.id,
        status_field="status",
        failure_value=ReviewRefresh.Status.FAILED,
        work=lambda: run_refresh(refresh.id),
    )
    return refresh


def _store(snapshot: ReviewSnapshot, body: dict) -> None:
    fetched = read_google(body) if snapshot.source.kind == ReviewSource.Kind.GOOGLE else read_trustpilot(body)
    rows = fetched.reviews
    with transaction.atomic():
        Review.objects.bulk_create(Review(snapshot=snapshot, **r) for r in rows)
        ReviewSnapshot.objects.filter(pk=snapshot.pk, status=SNAP.PENDING).update(
            status=SNAP.DONE,
            rating=fetched.rating,
            total_reviews=fetched.total_reviews,
            fetched=len(rows),
            breakdown=stats.breakdown(rows),
            reply_rate=stats.reply_rate(rows),
            recent_avg=stats.recent_average(rows, timezone.now()),
            highlights=fetched.highlights,
            finished_at=timezone.now(),
        )


def _poll_one(snapshot: ReviewSnapshot) -> None:
    _, get_path = TASKS[snapshot.source.kind]
    try:
        body = get_task_result(get_path.format(id=snapshot.task_id), timeout=CALL_TIMEOUT)
    except API_ERRORS:
        body = {}
    status = first_task(body).get("status_code")
    if status == READY:
        _store(snapshot, body)
    elif status in NO_RESULTS:
        _store(snapshot, {})
    elif status in IN_QUEUE or status is None:
        if snapshot.created_at < timezone.now() - EXPIRE_AFTER:
            ReviewSnapshot.objects.filter(pk=snapshot.pk, status=SNAP.PENDING).update(
                status=SNAP.EXPIRED, error="No answer within a day."
            )
    else:
        ReviewSnapshot.objects.filter(pk=snapshot.pk, status=SNAP.PENDING).update(
            status=SNAP.FAILED, error=f"Task failed ({status})."
        )


def finish_ready_refreshes() -> None:
    for refresh in ReviewRefresh.objects.filter(status=ReviewRefresh.Status.RUNNING):
        snaps = list(refresh.snapshots.values_list("status", flat=True))
        if SNAP.PENDING in snaps:
            continue
        ok = SNAP.DONE in snaps
        ReviewRefresh.objects.filter(pk=refresh.pk, status=ReviewRefresh.Status.RUNNING).update(
            status=ReviewRefresh.Status.DONE if ok else ReviewRefresh.Status.FAILED,
            finished_at=timezone.now(),
        )


def _release_unsubmitted() -> None:
    """A worker that died before submitting leaves a snapshot with no task; never resubmit."""
    cutoff = timezone.now() - STUCK_UNSUBMITTED
    ReviewSnapshot.objects.filter(status=SNAP.PENDING, task_id="", created_at__lt=cutoff).update(
        status=SNAP.FAILED, error="Interrupted before reviews were requested."
    )


def poll() -> int:
    _release_unsubmitted()
    pending = ReviewSnapshot.objects.select_related("source").filter(status=SNAP.PENDING).exclude(task_id="")
    seen = 0
    for snapshot in pending.order_by("created_at")[:200]:
        seen += 1
        _poll_one(snapshot)
    finish_ready_refreshes()
    return seen
