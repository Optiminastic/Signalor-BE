"""Signals > AI mentions endpoints (scoped like every run endpoint)."""

from __future__ import annotations

from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.signals.models import AiMentionConfig, AiMentionSnapshot
from apps.signals.scoping import org_for
from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from .market import CHATGPT_MARKET, MARKETS
from .service import (
    ACTIVE,
    STALE_AFTER,
    RefreshRefused,
    brand_for,
    check_can_start,
    is_configured,
    start_refresh,
)

TREND_WEEKS = 12
QUESTIONS_SHOWN = 50
REFUSAL_STATUS = {
    "not_configured": status.HTTP_503_SERVICE_UNAVAILABLE,
    "running": status.HTTP_409_CONFLICT,
    "too_soon": status.HTTP_429_TOO_MANY_REQUESTS,
    "budget": status.HTTP_429_TOO_MANY_REQUESTS,
}


def _players(snap: AiMentionSnapshot) -> list[dict]:
    total = sum(v.get("mentions", 0) for v in snap.totals.values()) or 0
    rows = [
        {
            "domain": domain,
            "is_brand": domain == snap.brand_domain,
            "mentions": v.get("mentions", 0),
            "ai_search_volume": v.get("ai_search_volume", 0),
            "share": round(100 * v.get("mentions", 0) / total, 1) if total else None,
            "platforms": v.get("platforms", {}),
        }
        for domain, v in snap.totals.items()
    ]
    return sorted(rows, key=lambda r: (not r["is_brand"], -r["mentions"]))


def _question(q) -> dict:
    return {
        "platform": q.platform,
        "question": q.question,
        "ai_search_volume": q.ai_search_volume,
        "answer_excerpt": q.answer_excerpt,
        "sources": q.sources,
        "brand_cited": q.brand_cited,
        "competitors_named": q.competitors_named,
    }


def _questions(snap: AiMentionSnapshot, kind: str) -> list[dict]:
    rows = snap.questions.filter(kind=kind).order_by("-ai_search_volume", "id")[:QUESTIONS_SHOWN]
    return [_question(q) for q in rows]


def _brand_point(snap: AiMentionSnapshot) -> dict:
    brand = snap.totals.get(snap.brand_domain, {})
    players = _players(snap)
    share = next((p["share"] for p in players if p["is_brand"]), None) if len(players) > 1 else None
    return {
        "date": snap.finished_at,
        "mentions": brand.get("mentions", 0),
        "ai_search_volume": brand.get("ai_search_volume", 0),
        "share": share,
    }


def _latest(done: list[AiMentionSnapshot]) -> dict | None:
    if not done:
        return None
    snap = done[0]
    previous = _brand_point(done[1]) if len(done) > 1 else None
    return {
        **_brand_point(snap),
        "previous": previous,
        "market": snap.market,
        "brand_domain": snap.brand_domain,
        "error": snap.error,
        "players": _players(snap),
        "brand_questions": _questions(snap, "brand"),
        "gap_questions": _questions(snap, "gap"),
    }


def _last_attempt(org) -> dict | None:
    snap = AiMentionSnapshot.objects.filter(organization=org).order_by("-created_at").first()
    if snap is None:
        return None
    running = snap.status in ACTIVE and snap.created_at >= timezone.now() - STALE_AFTER
    return {
        "status": "running" if running else snap.status,
        "error": snap.error,
        "created_at": snap.created_at,
    }


class AiMentionsView(APIView):
    """GET runs/s/<slug>/ai-mentions/ - latest snapshot, weekly trend, market and state."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        _run, org, err = org_for(request, slug)
        if err is not None:
            return err
        done = list(
            AiMentionSnapshot.objects.filter(organization=org, status=AiMentionSnapshot.Status.DONE).order_by(
                "-created_at"
            )[:TREND_WEEKS]
        )
        market = brand_for(org).market
        return Response(
            {
                "configured": is_configured(),
                "market": {"code": market.code, "name": market.name},
                "markets": [{"code": m.code, "name": m.name} for m in MARKETS.values()],
                "chatgpt_market": CHATGPT_MARKET.name,
                "last_attempt": _last_attempt(org),
                "latest": _latest(done),
                "trend": [_brand_point(s) for s in reversed(done)],
            }
        )


class AiMentionsRefreshView(APIView):
    """POST runs/s/<slug>/ai-mentions/refresh/ - at most once a day per brand, within the daily budget."""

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
        snap = start_refresh(org)
        return Response({"id": snap.id, "status": snap.status}, status=status.HTTP_202_ACCEPTED)


class AiMentionsMarketView(APIView):
    """PATCH runs/s/<slug>/ai-mentions/market/ {"market": "GB"} - blank resets to the site's default."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def patch(self, request, slug):
        _run, org, err = org_for(request, slug)
        if err is not None:
            return err
        code = str(request.data.get("market") or "").upper()
        if code and code not in MARKETS:
            return Response({"detail": "Unknown market."}, status=status.HTTP_400_BAD_REQUEST)
        AiMentionConfig.objects.update_or_create(organization=org, defaults={"market": code})
        market = brand_for(org).market
        return Response({"market": {"code": market.code, "name": market.name}})
