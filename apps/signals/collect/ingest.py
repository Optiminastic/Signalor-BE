"""Record what the script sent. Called only after the payload has been validated and
the site, origin and user agent accepted by the view."""

from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from urllib.parse import urlparse

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import F, Q
from django.db.models.functions import Greatest

from apps.signals.models import TrackedConversion, TrackedPageview, TrackedVisit, TrackerSite

from . import privacy
from .payload import Batch, Event
from .sources import attribute

logger = logging.getLogger(__name__)

VISIT_GAP = timedelta(minutes=30)
# A browser pageview this soon after the server's for the same visitor and path is the same page.
ALIAS_WINDOW = timedelta(minutes=2)
DEDUPE_SECONDS = 24 * 3600
BACKLINK_CACHE_SECONDS = 600
MAX_PATH = 512
# Backlinks keep sending visits long after they go live, so every live one counts.
ALL_TIME = datetime(2000, 1, 1, tzinfo=UTC)


@dataclass(frozen=True)
class Client:
    """What the request says about the browser. Used, then dropped: never stored as is."""

    ip: str
    user_agent: str
    country: str
    origin_host: str


def host_of(url: str) -> str:
    return urlparse(url or "").netloc.lower().split(":")[0].removeprefix("www.")


def site_host(site: TrackerSite) -> str:
    return host_of(site.organization.url or "")


def allowed_origin(site: TrackerSite, origin_host: str) -> bool:
    """The page sending events must be on the brand's domain (or a subdomain), or on
    one of the site's listed extra domains."""
    own = site_host(site)
    extra = {d.lower().removeprefix("www.") for d in site.extra_domains or []}
    host = origin_host.lower().removeprefix("www.")
    if not host:
        return False
    return host in extra or bool(own) and (host == own or host.endswith(f".{own}"))


def backlink_hosts(site: TrackerSite) -> dict[str, str]:
    """Host -> the one live backlink action on it. Hosts with several actions are left
    out: a referrer only carries the site, so it can't say which one was clicked."""

    def build() -> dict[str, str]:
        from apps.signals.ledger.adapters import growth_actions

        actions = growth_actions(site.organization, ALL_TIME)
        by_host: dict[str, list[str]] = {}
        for a in actions:
            if a.placed_on:
                by_host.setdefault(a.placed_on, []).append(a.id)
        return {host: ids[0] for host, ids in by_host.items() if len(ids) == 1}

    try:
        return cache.get_or_set(f"signals:backlinks:{site.pk}", build, BACKLINK_CACHE_SECONDS)
    except Exception:  # noqa: BLE001 - fall back to a direct lookup if the cache is down
        return build()


def _first_seen(event: Event, site: TrackerSite) -> bool:
    """True the first time this event id arrives for the site (a resent beacon is skipped)."""
    try:
        return bool(cache.add(f"signals:evt:{site.pk}:{event.id}", 1, DEDUPE_SECONDS))
    except Exception:  # noqa: BLE001 - the database's unique event id still dedupes pageviews
        return True


def open_visit(site: TrackerSite, client: Client, now: datetime) -> TrackedVisit | None:
    vh = privacy.visitor_hash(privacy.daily_salt(now.date()), site.pk, client.ip, client.user_agent)
    return (
        TrackedVisit.objects.filter(site=site, visitor_hash=vh, last_seen_at__gte=now - VISIT_GAP)
        .order_by("-last_seen_at")
        .first()
    )


def _visit(site: TrackerSite, event: Event, client: Client, now: datetime) -> TrackedVisit:
    """The visitor's open visit, or a new one credited from this first page."""
    existing = open_visit(site, client, now)
    if existing:
        return existing
    vh = privacy.visitor_hash(privacy.daily_salt(now.date()), site.pk, client.ip, client.user_agent)
    credit = attribute(event.url, event.referrer, site_host(site), backlink_hosts(site))
    return TrackedVisit.objects.create(
        site=site,
        visitor_hash=vh,
        started_at=now,
        last_seen_at=now,
        landing_path=urlparse(event.url).path[:MAX_PATH],
        source=credit.source,
        source_detail=credit.detail[:255],
        action_id=credit.action_id,
        tagged=credit.tagged,
        country=client.country,
        device=privacy.device(client.user_agent),
        browser=privacy.browser(client.user_agent),
    )


def _alias_server_pageview(visit: TrackedVisit, event: Event, path: str, now: datetime) -> bool:
    """When the site's middleware already reported this page, link the browser's id to
    it instead of counting the page twice. True when linked."""
    page = (
        TrackedPageview.objects.filter(
            visit=visit, path=path, alias_id__isnull=True, at__gte=now - ALIAS_WINDOW
        )
        .order_by("-at")
        .first()
    )
    if page is None:
        return False
    TrackedPageview.objects.filter(pk=page.pk).update(alias_id=event.id)
    return True


def record_pageview(
    site: TrackerSite, event: Event, client: Client, now: datetime, *, from_server: bool = False
) -> bool:
    visit = _visit(site, event, client, now)
    path = urlparse(event.url).path[:MAX_PATH]
    if not from_server and site.server_pageviews_at and _alias_server_pageview(visit, event, path, now):
        return True
    try:
        with transaction.atomic():
            # Path only: a query string can carry emails or tokens.
            TrackedPageview.objects.create(visit=visit, event_id=event.id, path=path, at=now)
    except IntegrityError:
        return False  # already stored
    TrackedVisit.objects.filter(pk=visit.pk).update(pageviews=F("pageviews") + 1, last_seen_at=now)
    return True


def _engage(site: TrackerSite, event: Event) -> bool:
    """Seconds and scroll are cumulative for the pageview, so keep the largest seen."""
    by_id = Q(event_id=event.pv) | Q(alias_id=event.pv)
    page = TrackedPageview.objects.filter(by_id, visit__site=site).first() if event.pv else None
    if page is None:
        return False
    extra = max(0, event.seconds - page.seconds_visible)
    TrackedPageview.objects.filter(pk=page.pk).update(
        seconds_visible=Greatest(F("seconds_visible"), event.seconds),
        max_scroll=Greatest(F("max_scroll"), event.scroll),
    )
    if extra:
        TrackedVisit.objects.filter(pk=page.visit_id).update(engaged_seconds=F("engaged_seconds") + extra)
    return True


def _conversion_visit(site: TrackerSite, event: Event, client: Client, now: datetime) -> TrackedVisit | None:
    """The visit a conversion belongs to: its pageview's, else the visitor's open one."""
    if event.pv:
        page = (
            TrackedPageview.objects.select_related("visit")
            .filter(Q(event_id=event.pv) | Q(alias_id=event.pv), visit__site=site)
            .first()
        )
        if page:
            return page.visit
    return open_visit(site, client, now)


def order_hash(site: TrackerSite, order_id: str) -> str:
    """The order id is never stored; this hash only lets a repeated purchase be skipped."""
    return hashlib.sha256(f"{site.pk}|{order_id}".encode()).hexdigest() if order_id else ""


def _conversion(site: TrackerSite, event: Event, client: Client, now: datetime) -> bool:
    visit = _conversion_visit(site, event, client, now)
    if visit is None or event.name is None:
        return False  # no visit to credit it to (the script loaded too late)
    try:
        with transaction.atomic():
            TrackedConversion.objects.create(
                site=site,
                visit=visit,
                kind=event.name,
                value=Decimal(str(round(event.value, 2))),
                currency=event.currency.upper(),
                order_hash=order_hash(site, event.order) if event.name == "purchase" else "",
                event_id=event.id,
                at=now,
            )
    except IntegrityError:
        return False  # this event, or this order, is already counted
    return True


def _store(site: TrackerSite, event: Event, client: Client, now: datetime) -> bool:
    if event.type == "pageview":
        return record_pageview(site, event, client, now)
    if event.type == "conversion":
        return _conversion(site, event, client, now)
    return _engage(site, event)


def record(site: TrackerSite, batch: Batch, client: Client, now: datetime) -> int:
    """Store the batch; returns how many events were stored."""
    stored = 0
    for event in batch.events:
        if not _first_seen(event, site):
            continue
        stored += int(_store(site, event, client, now))
    if stored:
        TrackerSite.objects.filter(pk=site.pk, first_event_at__isnull=True).update(first_event_at=now)
        TrackerSite.objects.filter(pk=site.pk).update(last_event_at=now)
    return stored
