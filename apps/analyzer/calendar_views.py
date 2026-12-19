"""Content articles on the Calendar: what's planned, scheduled and published, and scheduling several at once.

Access follows the drafts (``draft_views._brand_run``).
"""

from __future__ import annotations

from datetime import date

from django.utils import timezone
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from .draft_views import _brand_run
from .publish_views import _parse_when
from .services import article_calendar
from .services.article_calendar import BatchItem
from .services.article_publishing import RequestError

DEFAULT_DAYS = 42


class ArticleCalendarView(APIView):
    """GET runs/s/<slug>/content/calendar/articles/?start=YYYY-MM-DD&days=N → article entries in that range."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, _, err = _brand_run(request, slug, write=False)
        if err:
            return err
        today = timezone.localdate()
        try:
            start = date.fromisoformat(request.query_params.get("start") or "")
        except ValueError:
            start = today.replace(day=1)
        try:
            days = int(request.query_params.get("days") or DEFAULT_DAYS)
        except ValueError:
            days = DEFAULT_DAYS
        days = max(1, min(days, article_calendar.MAX_RANGE_DAYS))
        entries = article_calendar.items(run.organization_id, start, days)
        return Response({"start": start.isoformat(), "days": days, "items": entries})


def _batch(raw) -> tuple[list[BatchItem], str]:
    if not isinstance(raw, list):
        return [], "Give the articles to schedule."
    out: list[BatchItem] = []
    for row in raw[: article_calendar.MAX_BATCH + 1]:
        if not isinstance(row, dict):
            return [], "Each article needs an id and a publish time."
        try:
            article_id = int(row.get("article_id"))
        except (TypeError, ValueError):
            return [], "Each article needs an id."
        when, ok = _parse_when(row.get("publish_at"))
        if not ok or when is None:
            return [], "Each article needs a valid publish time."
        out.append(BatchItem(article_id=article_id, publish_at=when))
    return out, ""


class ArticleScheduleView(APIView):
    """POST runs/s/<slug>/content/calendar/schedule/ {platform, items: [{article_id, publish_at}]}

    Schedules each article on the brand's site at its own time. Every article is
    checked on its own (finished, fact check passed, time in range); the result
    lists which were scheduled and why any weren't.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        run, email, err = _brand_run(request, slug, write=True)
        if err:
            return err
        batch, problem = _batch(request.data.get("items"))
        if problem:
            return Response({"detail": problem}, status=400)
        try:
            results = article_calendar.schedule_batch(
                run.organization_id, str(request.data.get("platform") or ""), batch, email
            )
        except RequestError as exc:
            return Response({"detail": str(exc)}, status=exc.status)
        return Response({"results": results})
