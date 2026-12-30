"""
Reply actions: threads the owner may answer, with a suggested draft (Reddit and Quora).

- **Weekly picks**: up to ``WEEKLY_PICKS`` new threads a week become actions, chosen in
  code from the on-topic questions where the brand isn't mentioned (AI-cited first).
  Replying to many threads at once reads as spam on Reddit, hence the small number.
- **Owner picks**: asking for a draft on any listed thread makes it an action too.
- **Drafts** are written only when the owner asks (``draft``), at most
  ``DAILY_DRAFTS`` a day per brand, and never posted by Signalor.

A thread gets one row ever (unique per brand), so it is never suggested twice and
survives new analyses. Thread details always come from the brand's own collected
threads, never from the request.
"""

from __future__ import annotations

from datetime import timedelta

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.organizations.models import Organization

from ...models import CommunityReply, GrowthProgram, ReplyGeneration
from ..execution.brand import brand_card, display_name
from ..outreach.allowance import allowance
from ..positioning.inputs import bare_domain
from . import naturalness, report, topic, writer

PLATFORMS = ("reddit", "quora")
WEEKLY_PICKS = 5
DAILY_DRAFTS = 20
PICK_WINDOW = timedelta(days=7)


class DraftLimitReached(Exception):
    pass


class MonthlyAllowanceUsed(DraftLimitReached):
    """The plan's monthly allowance of drafts is used up (a daily-cap hit is the plain parent)."""


class DraftFailed(Exception):
    pass


def _from_row(organization: Organization, platform: str, row: dict, origin: str) -> CommunityReply:
    return CommunityReply(
        organization=organization,
        platform=platform,
        thread_key=row["key"],
        url=row["url"],
        title=row["title"][:300],
        snippet=row["snippet"],
        community=row["community"][:100],
        engines=row["engines"],
        origin=origin,
    )


def pick_weekly(organization: Organization, platform: str, rows: list[dict]) -> int:
    """Top up this week's picks from ``rows`` (on-topic, best first). Idempotent. Returns how many were added."""
    since = timezone.now() - PICK_WINDOW
    recent = CommunityReply.objects.filter(
        organization=organization,
        platform=platform,
        origin=CommunityReply.Origin.WEEKLY,
        created_at__gte=since,
    ).count()
    room = WEEKLY_PICKS - recent
    if room <= 0:
        return 0
    known = set(CommunityReply.objects.filter(organization=organization).values_list("thread_key", flat=True))
    fresh = [r for r in report.opportunities(rows) if r["key"] not in known][:room]
    CommunityReply.objects.bulk_create(
        [_from_row(organization, platform, r, CommunityReply.Origin.WEEKLY) for r in fresh],
        ignore_conflicts=True,
    )
    return len(fresh)


def actions(organization: Organization, platform: str, program: GrowthProgram | None) -> list[CommunityReply]:
    """Every reply action for the brand, after topping up this week's picks."""
    rows, _ = report.thread_rows(organization, platform, program)
    pick_weekly(organization, platform, rows)
    return list(
        CommunityReply.objects.filter(organization=organization, platform=platform).order_by("-created_at")
    )


def for_thread(organization: Organization, platform: str, key: str, program: GrowthProgram | None):
    """The action for one of the brand's listed threads (made on first ask), or None if it isn't listed."""
    existing = CommunityReply.objects.filter(organization=organization, thread_key=key).first()
    if existing is not None:
        return existing
    rows, _ = report.thread_rows(organization, platform, program)
    row = next((r for r in rows if r["key"] == key), None)
    if row is None:
        return None
    reply = _from_row(organization, platform, row, CommunityReply.Origin.OWNER)
    try:
        with transaction.atomic():
            reply.save()
        return reply
    except IntegrityError:  # a concurrent ask made it first
        return CommunityReply.objects.get(organization=organization, thread_key=key)


def drafts_today(organization: Organization) -> int:
    start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
    return ReplyGeneration.objects.filter(organization=organization, created_at__gte=start).count()


def _brand_input(org: Organization) -> writer.BrandInput:
    """The owner's own facts win; the auto-built brand card is only a fallback."""
    facts = topic.facts_for(org) or brand_card(org)
    return writer.BrandInput(name=display_name(org), domain=bare_domain(org.url or ""), facts=facts)


def draft(reply: CommunityReply, variant: str, actor_email: str, angle: str = "") -> CommunityReply:
    """Write a fresh suggested reply. Raises DraftLimitReached / DraftFailed. Network."""
    org = reply.organization
    if drafts_today(org) >= DAILY_DRAFTS:
        raise DraftLimitReached
    if allowance(org).exhausted:
        raise MonthlyAllowanceUsed
    brand = _brand_input(org)
    reply.angle = (angle or "").strip()[:300]
    thread = writer.ThreadInput(
        title=reply.title,
        snippet=reply.snippet,
        community=reply.community,
        platform=reply.platform,
        angle=reply.angle,
    )
    text = writer.write(thread, brand, variant)
    if not text:
        raise DraftFailed
    ReplyGeneration.objects.create(organization=org, reply=reply, variant=variant, actor_email=actor_email)
    reply.variant, reply.suggested_text, reply.edited_text = variant, text, ""
    reply.drafted_at = timezone.now()
    reply.save(
        update_fields=["variant", "suggested_text", "edited_text", "angle", "drafted_at", "updated_at"]
    )
    return reply


def update(reply: CommunityReply, *, edited_text: str | None, status: str | None) -> CommunityReply:
    """Save the owner's edit and/or mark the action posted, dismissed or open again."""
    fields = ["updated_at"]
    if edited_text is not None:
        reply.edited_text = edited_text
        fields.append("edited_text")
    if status is not None and status != reply.status:
        reply.status = status
        reply.done_at = None if status == CommunityReply.Status.OPEN else timezone.now()
        fields += ["status", "done_at"]
    reply.save(update_fields=fields)
    return reply


def serialize(reply: CommunityReply) -> dict:
    return {
        "id": reply.id,
        "key": reply.thread_key,
        "platform": reply.platform,
        "url": reply.url,
        "title": reply.title,
        "snippet": reply.snippet,
        "community": reply.community,
        "engines": reply.engines,
        "origin": reply.origin,
        "status": reply.status,
        "variant": reply.variant,
        "suggested_text": reply.suggested_text,
        "edited_text": reply.edited_text,
        "text": reply.edited_text or reply.suggested_text,
        "angle": reply.angle,
        # Phrases that still read as machine-written, for the owner to fix before posting.
        "flags": naturalness.tells(reply.edited_text or reply.suggested_text),
        "drafted_at": reply.drafted_at.isoformat() if reply.drafted_at else None,
        "done_at": reply.done_at.isoformat() if reply.done_at else None,
        "created_at": reply.created_at.isoformat(),
    }
