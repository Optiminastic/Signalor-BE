"""Reviews: the brand's rating on each connected review site, from the latest refresh.

Ratings and counts only. Individual reviews and reviewer names are never read here.
"""

from __future__ import annotations

from apps.signals.models import ReviewSnapshot, ReviewSource

from ..scope import BrandScope, Query

NO_SOURCES = "no review site is connected yet"


def _latest(source: ReviewSource) -> ReviewSnapshot | None:
    return source.snapshots.filter(status=ReviewSnapshot.Status.DONE).order_by("-created_at").first()


def _row(source: ReviewSource, full: bool) -> dict:
    snap = _latest(source)
    row: dict = {"site": source.kind, "listing": source.name}
    if snap is None:
        return {**row, "status": "not fetched yet"}
    row.update({"rating": snap.rating, "total_reviews": snap.total_reviews})
    if full:
        row.update(
            {
                "recent_average": snap.recent_avg,
                "share_replied_to": snap.reply_rate,
                "by_stars": snap.breakdown,
                "fetched": (snap.finished_at or snap.created_at).date().isoformat(),
            }
        )
    return row


def _sources(scope: BrandScope):
    return ReviewSource.objects.filter(organization=scope.organization).order_by("kind", "id")


def summary(scope: BrandScope) -> dict | str:
    rows = [_row(source, full=False) for source in _sources(scope)]
    return {"sites": rows} if rows else NO_SOURCES


def detail(scope: BrandScope, query: Query) -> dict:
    rows = [_row(source, full=True) for source in _sources(scope)[: query.limit]]
    return {"sites": rows} if rows else {"status": NO_SOURCES}
