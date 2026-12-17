"""Articles on the Calendar: planned (written the day before), scheduled on the site, and published.

Each article shows once per site, at its latest state: a scheduled send at its
publish time, a live send on the day it went live, otherwise its planned day.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from django.utils import timezone

from ..models import ArticlePublication, ContentDraft
from . import article_publishing
from .article_publishing import RequestError, SendRequest

Pub = ArticlePublication
MAX_RANGE_DAYS = 190
MAX_BATCH = 30
CURRENT = (Pub.Status.QUEUED, Pub.Status.SENDING, Pub.Status.DONE, Pub.Status.UNKNOWN)


def _title(d: ContentDraft) -> str:
    return d.title or d.topic


def _pub_item(p: Pub) -> dict | None:
    if p.mode == Pub.Mode.SCHEDULED and p.publish_at:
        kind, at = "scheduled", p.publish_at
    elif p.mode == Pub.Mode.LIVE and p.status == Pub.Status.DONE:
        kind, at = "published", p.updated_at
    else:
        return None
    return {
        "key": f"pub-{p.id}",
        "kind": kind,
        "at": at.isoformat(),
        "day": timezone.localtime(at).date().isoformat(),
        "draft_id": p.draft_id,
        "publication_id": p.id,
        "title": _title(p.draft),
        "status": p.status,
        "platform": p.platform,
        "url": p.url,
        "edit_url": p.edit_url,
    }


def _planned_item(d: ContentDraft) -> dict:
    return {
        "key": f"draft-{d.id}",
        "kind": "planned",
        "at": None,
        "day": d.scheduled_for.isoformat(),
        "draft_id": d.id,
        "publication_id": None,
        "title": _title(d),
        "status": d.status,
        "platform": "",
        "url": "",
        "edit_url": "",
    }


def _latest_sends(org_id: int) -> list[Pub]:
    """The newest current send per article and site."""
    seen: set[tuple[int, str]] = set()
    out: list[Pub] = []
    rows = Pub.objects.filter(organization_id=org_id, status__in=CURRENT).select_related("draft")
    for p in rows.order_by("-created_at", "-id")[:1000]:
        if (p.draft_id, p.platform) in seen:
            continue
        seen.add((p.draft_id, p.platform))
        out.append(p)
    return out


def items(org_id: int, start: date, days: int) -> list[dict]:
    end = start + timedelta(days=max(1, min(days, MAX_RANGE_DAYS)))
    sent = [i for i in map(_pub_item, _latest_sends(org_id)) if i]
    on_site = {i["draft_id"] for i in sent}
    planned = ContentDraft.objects.filter(
        organization_id=org_id, scheduled_for__gte=start, scheduled_for__lt=end
    ).exclude(settings={})
    out = [i for i in sent if start.isoformat() <= i["day"] < end.isoformat()]
    out += [_planned_item(d) for d in planned if d.id not in on_site]
    return sorted(out, key=lambda i: (i["day"], i["at"] or ""))


@dataclass(frozen=True)
class BatchItem:
    article_id: int
    publish_at: datetime


def schedule_batch(org_id: int, platform: str, batch: list[BatchItem], email: str) -> list[dict]:
    """Schedule each article on its own; one refusal doesn't stop the others."""
    if not batch or len(batch) > MAX_BATCH:
        raise RequestError(f"Pick 1 to {MAX_BATCH} articles.")
    drafts = ContentDraft.objects.filter(organization_id=org_id, pk__in=[b.article_id for b in batch])
    by_id = {d.id: d for d in drafts}
    results = []
    for b in batch:
        draft = by_id.get(b.article_id)
        if draft is None:
            results.append({"article_id": b.article_id, "ok": False, "detail": "Article not found."})
            continue
        try:
            pub, _ = article_publishing.request_send(
                draft, SendRequest(platform=platform, mode=Pub.Mode.SCHEDULED, publish_at=b.publish_at), email
            )
        except RequestError as exc:
            results.append({"article_id": b.article_id, "ok": False, "detail": str(exc)})
            continue
        results.append({"article_id": b.article_id, "ok": True, "detail": "", "publication_id": pub.id})
    return results
