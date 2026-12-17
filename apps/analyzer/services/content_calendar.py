"""Publishing calendar for the Content page: planned pages by day.

A calendar entry is a ContentDraft with a ``scheduled_for`` day. Adding a keyword
creates a queued entry (not written yet) and looks up its search volume and
keyword difficulty. Queued entries are written the day before they're due by
``write_due_content`` (or straight away with "Write now"), so they're ready to
review on the day; the person marks them published once live.
"""

from __future__ import annotations

import logging
from datetime import date, timedelta

from django.utils import timezone

from apps.integrations.services import dataforseo

from ..models import ContentDraft
from . import content_drafts

logger = logging.getLogger("apps")

MAX_DAYS_AHEAD = 90
WRITE_DAYS_AHEAD = 1
MAX_WRITES_PER_RUN = 20


class CalendarError(Exception):
    """A reason an entry can't be scheduled, worded for the person."""


def check_day(day: date, *, today: date | None = None) -> None:
    today = today or timezone.localdate()
    if day < today:
        raise CalendarError("Pick today or a later day.")
    if day > today + timedelta(days=MAX_DAYS_AHEAD):
        raise CalendarError(f"Pick a day within the next {MAX_DAYS_AHEAD} days.")


def keyword_metrics(keyword: str) -> tuple[int | None, int | None]:
    """(search volume, keyword difficulty), each None when unavailable. Never raises."""
    term = keyword.strip().lower()
    try:
        volume = dataforseo.fetch_search_volume([term]).get(term)
    except Exception:  # noqa: BLE001 - demand data is a nice-to-have, never blocks planning
        logger.info("calendar: search volume unavailable for %r", term)
        volume = None
    try:
        difficulty = dataforseo.fetch_keyword_difficulty([term]).get(term)
    except Exception:  # noqa: BLE001
        logger.info("calendar: keyword difficulty unavailable for %r", term)
        difficulty = None
    return volume, difficulty


def add_entry(run, day: date, created_by: str, *, prompt: str = "", keyword: str = "") -> ContentDraft:
    """Plan a page for ``day``.

    A prompt (the question buyers ask AI engines) is what the page answers; the writer
    picks its target keyword and that keyword's volume and difficulty are looked up once
    it's written. A keyword entry (the older way) is looked up now.
    """
    check_day(day)
    common = {
        "organization_id": run.organization_id,
        "analysis_run": run,
        "scheduled_for": day,
        "status": ContentDraft.Status.QUEUED,
        "created_by": created_by,
    }
    if prompt:
        return ContentDraft.objects.create(topic=prompt, prompts=[{"text": prompt, "volume": None}], **common)
    volume, difficulty = keyword_metrics(keyword)
    return ContentDraft.objects.create(
        topic=keyword, keyword=keyword, search_volume=volume, keyword_difficulty=difficulty, **common
    )


MAX_RANGE_DAYS = 42  # a month view: six weeks


def week_entries(organization_id: int, start: date, days: int = 7) -> list[ContentDraft]:
    days = max(1, min(days, MAX_RANGE_DAYS))
    return list(
        ContentDraft.objects.filter(
            organization_id=organization_id,
            scheduled_for__gte=start,
            scheduled_for__lt=start + timedelta(days=days),
        ).order_by("scheduled_for", "created_at")
    )


def write_now(draft: ContentDraft, *, today: date | None = None) -> bool:
    """Whether a new draft is written straight away: unplanned, or planned for tomorrow or sooner.

    A planned one due soon is switched to generating here; later ones wait for ``write_due``.
    """
    if draft.scheduled_for is None:
        return True
    today = today or timezone.localdate()
    if draft.scheduled_for > today + timedelta(days=WRITE_DAYS_AHEAD):
        return False
    draft.status = ContentDraft.Status.GENERATING
    draft.save(update_fields=["status", "updated_at"])
    return True


def start_writing(draft: ContentDraft) -> None:
    """Queued (or failed) entry -> generating, then write it in the background."""
    draft.status = ContentDraft.Status.GENERATING
    draft.error = ""
    draft.save(update_fields=["status", "error", "updated_at"])
    content_drafts.start_generation(draft.id)


def write_due(*, today: date | None = None, limit: int = MAX_WRITES_PER_RUN) -> int:
    """Write queued entries due by tomorrow, oldest first. Returns how many were written."""
    today = today or timezone.localdate()
    due = ContentDraft.objects.filter(
        status=ContentDraft.Status.QUEUED, scheduled_for__lte=today + timedelta(days=WRITE_DAYS_AHEAD)
    ).order_by("scheduled_for", "id")[:limit]
    written = 0
    for draft in due:
        draft.status = ContentDraft.Status.GENERATING
        draft.save(update_fields=["status", "updated_at"])
        content_drafts.generate_draft(draft.id)  # sequential: a cron run, not a request
        written += 1
    return written
