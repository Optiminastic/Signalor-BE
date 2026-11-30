"""Shopping > Reviews endpoints (scoped like every run endpoint)."""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.signals.models import Review, ReviewRefresh, ReviewSnapshot, ReviewSource, ShoppingCheck
from apps.signals.scoping import org_for
from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from . import stats
from .service import RefreshRefused, check_can_start, is_configured, start_refresh

TREND_POINTS = 12
NEEDS_REPLY_SHOWN = 20
RECENT_SHOWN = 50
REFUSAL_STATUS = {
    "not_configured": status.HTTP_503_SERVICE_UNAVAILABLE,
    "running": status.HTTP_409_CONFLICT,
    "too_soon": status.HTTP_429_TOO_MANY_REQUESTS,
    "budget": status.HTTP_429_TOO_MANY_REQUESTS,
}
DONE = ReviewSnapshot.Status.DONE


def _review(r: Review, kind: str) -> dict:
    return {
        "source": kind,
        "rating": r.rating,
        "title": r.title,
        "text": r.text,
        "author": r.author,
        "posted_at": r.posted_at,
        "replied": r.replied,
        "reply_excerpt": r.reply_excerpt,
        "url": r.url,
        "verified": r.verified,
        "needs_reply": stats.needs_reply(r.rating, r.replied),
    }


def _snapshot(s: ReviewSnapshot, previous: ReviewSnapshot | None) -> dict:
    change = (
        round(s.rating - previous.rating, 2)
        if s.rating is not None and previous and previous.rating is not None
        else None
    )
    return {
        "status": s.status,
        "rating": s.rating,
        "rating_change": change,
        "total_reviews": s.total_reviews,
        "fetched": s.fetched,
        "breakdown": s.breakdown,
        "reply_rate": s.reply_rate,
        "recent_avg": s.recent_avg,
        "highlights": s.highlights,
        "error": s.error,
        "finished_at": s.finished_at,
    }


def _source(src: ReviewSource) -> tuple[dict, ReviewSnapshot | None]:
    done = list(src.snapshots.filter(status=DONE).order_by("-created_at")[:TREND_POINTS])
    attempt = src.snapshots.order_by("-created_at").first()
    latest = done[0] if done else None
    body = {
        "kind": src.kind,
        "name": src.name,
        "url": src.url,
        "latest": _snapshot(latest, done[1] if len(done) > 1 else None) if latest else None,
        "last_attempt": {"status": attempt.status, "error": attempt.error} if attempt else None,
        "trend": [
            {"date": s.finished_at, "rating": s.rating, "total_reviews": s.total_reviews}
            for s in reversed(done)
        ],
    }
    return body, latest


def _reviews(latest: list[tuple[str, ReviewSnapshot]]) -> tuple[list[dict], list[dict]]:
    rows = [_review(r, kind) for kind, snap in latest for r in snap.reviews.all()]
    rows.sort(key=lambda r: r["posted_at"].timestamp() if r["posted_at"] else 0, reverse=True)
    return [r for r in rows if r["needs_reply"]][:NEEDS_REPLY_SHOWN], rows[:RECENT_SHOWN]


def _product_ratings(org) -> list[dict]:
    check = (
        ShoppingCheck.objects.filter(organization=org, status=ShoppingCheck.Status.DONE)
        .order_by("-created_at")
        .first()
    )
    if check is None:
        return []
    listings = check.listings.select_related("page").filter(found=True)
    rows = [
        {
            "url": li.page.url,
            "name": li.page.name or li.page.title,
            "rating": li.rating,
            "reviews_count": li.reviews_count,
        }
        for li in listings
    ]
    return sorted(rows, key=lambda r: (r["rating"] is None, r["rating"] or 0))


def _last_refresh(org) -> dict | None:
    refresh = ReviewRefresh.objects.filter(organization=org).order_by("-created_at").first()
    return (
        {"status": refresh.status, "notes": refresh.notes, "created_at": refresh.created_at}
        if refresh
        else None
    )


class ReviewsView(APIView):
    """GET runs/s/<slug>/reviews/ - ratings per source, reviews needing a reply, recent reviews, product ratings."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        _run, org, err = org_for(request, slug)
        if err is not None:
            return err
        sources, latest = [], []
        for src in ReviewSource.objects.filter(organization=org).order_by("kind"):
            body, snap = _source(src)
            sources.append(body)
            if snap is not None:
                latest.append((src.kind, snap))
        needs, recent = _reviews(latest)
        return Response(
            {
                "configured": is_configured(),
                "last_refresh": _last_refresh(org),
                "sources": sources,
                "needs_reply": needs,
                "recent": recent,
                "product_ratings": _product_ratings(org),
            }
        )


class ReviewsRefreshView(APIView):
    """POST runs/s/<slug>/reviews/refresh/ - at most once a day per brand, within the daily budget."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        _run, org, err = org_for(request, slug)
        if err is not None:
            return err
        try:
            check_can_start(org)
        except RefreshRefused as refused:
            return Response(
                {"detail": str(refused), "code": refused.code}, status=REFUSAL_STATUS[refused.code]
            )
        refresh = start_refresh(org)
        return Response({"id": refresh.id, "status": refresh.status}, status=status.HTTP_202_ACCEPTED)
