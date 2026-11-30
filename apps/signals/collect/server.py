"""Server-side tracking for Next.js sites (Signals epic, Feature 6b).

The site's middleware reports every page request and AI-crawler hit, and its
order-success page reports orders, all from the server with a secret token. Nothing
in the browser can block or fake these, so visits are complete and orders verified.

The visitor's IP and user agent arrive server to server, are hashed into the same
daily visitor id the browser path uses, and are dropped: never stored.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Literal
from uuid import uuid4

from django.core import signing
from django.db import IntegrityError, transaction
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from apps.analyzer.crawler_bots import detect_bot
from apps.analyzer.models import CrawlerHit
from apps.signals.models import TrackedConversion, TrackedVisit, TrackerSite

from . import privacy
from .ingest import Client, open_visit, order_hash, record_pageview
from .payload import MAX_ORDER_ID, MAX_URL, MAX_VALUE, BadPayload, Event

MAX_SERVER_BODY = 64 * 1024
MAX_SERVER_EVENTS = 50
_SIGNER = signing.Signer(salt="signals.server-token", sep=".")


def server_token(site: TrackerSite) -> str:
    """The brand's secret server token. It covers the current public key, so rotating
    the key rotates this too."""
    return _SIGNER.sign(f"{site.pk}:{site.key}")


def site_for_token(token: str) -> TrackerSite | None:
    """The active site a token belongs to, or None when it's forged or rotated."""
    try:
        site_id, key = _SIGNER.unsign(token or "").split(":", 1)
    except (signing.BadSignature, ValueError):
        return None
    return (
        TrackerSite.objects.select_related("organization").filter(pk=site_id, key=key, is_active=True).first()
    )


class ServerEvent(BaseModel):
    model_config = ConfigDict(extra="ignore")

    type: Literal["pageview", "order", "crawler"]
    url: str = Field(default="", max_length=MAX_URL)
    referrer: str = Field(default="", max_length=MAX_URL)
    path: str = Field(default="/", max_length=512)
    ip: str = Field(default="", max_length=64)
    ua: str = Field(default="", max_length=512)
    order_id: str = Field(default="", max_length=MAX_ORDER_ID)
    value: float = Field(default=0, ge=0, le=MAX_VALUE)
    currency: str = Field(default="", pattern=r"^([A-Za-z]{3})?$")


class ServerBatch(BaseModel):
    events: list[ServerEvent] = Field(min_length=1, max_length=MAX_SERVER_EVENTS)


def parse_server_batch(body: bytes) -> ServerBatch:
    if len(body) > MAX_SERVER_BODY:
        raise BadPayload("body too large")
    try:
        return ServerBatch.model_validate(json.loads(body))
    except (ValueError, ValidationError) as exc:
        raise BadPayload("invalid payload") from exc


def _client(e: ServerEvent) -> Client:
    return Client(ip=e.ip, user_agent=e.ua, country="", origin_host="")


def _pageview_from_server(site: TrackerSite, e: ServerEvent, now: datetime) -> bool:
    if privacy.is_bot(e.ua):
        return False
    event = Event(id=uuid4(), type="pageview", url=e.url, referrer=e.referrer)
    stored = record_pageview(site, event, _client(e), now, from_server=True)
    if stored and site.server_pageviews_at is None:
        TrackerSite.objects.filter(pk=site.pk, server_pageviews_at__isnull=True).update(
            server_pageviews_at=now
        )
        site.server_pageviews_at = now
    return stored


def _order_visit(site: TrackerSite, e: ServerEvent, now: datetime) -> TrackedVisit:
    """The shopper's open visit; a direct one when there is none (another day or device)."""
    visit = open_visit(site, _client(e), now)
    if visit:
        return visit
    vh = privacy.visitor_hash(privacy.daily_salt(now.date()), site.pk, e.ip, e.ua)
    return TrackedVisit.objects.create(
        site=site, visitor_hash=vh, started_at=now, last_seen_at=now, source="direct"
    )


def _order(site: TrackerSite, e: ServerEvent, now: datetime) -> bool:
    """A verified purchase. If the browser already reported this order, that row is
    upgraded to verified with the server's value; a repeated server order counts once."""
    value = Decimal(str(round(e.value, 2)))
    digest = order_hash(site, e.order_id)
    fields = {"value": value, "currency": e.currency.upper(), "verified": True}
    if digest:
        existing = TrackedConversion.objects.filter(site=site, order_hash=digest).first()
        if existing:
            if not existing.verified:
                TrackedConversion.objects.filter(pk=existing.pk).update(**fields)
            return False
    try:
        with transaction.atomic():
            TrackedConversion.objects.create(
                site=site,
                visit=_order_visit(site, e, now),
                kind="purchase",
                order_hash=digest,
                event_id=uuid4(),
                at=now,
                **fields,
            )
    except IntegrityError:
        return False
    return True


def _crawler(site: TrackerSite, e: ServerEvent, now: datetime) -> bool:
    bot = detect_bot(e.ua)
    if not bot:
        return False
    CrawlerHit.objects.create(
        organization=site.organization, bot=bot, path=e.path[:512], user_agent=e.ua[:300], hit_at=now
    )
    return True


_HANDLERS = {"pageview": _pageview_from_server, "order": _order, "crawler": _crawler}


def record_server(site: TrackerSite, batch: ServerBatch, now: datetime) -> int:
    """Store a server batch; returns how many events were stored."""
    stored = sum(int(_HANDLERS[e.type](site, e, now)) for e in batch.events)
    if stored:
        TrackerSite.objects.filter(pk=site.pk, first_event_at__isnull=True).update(first_event_at=now)
        TrackerSite.objects.filter(pk=site.pk).update(last_event_at=now)
    return stored
