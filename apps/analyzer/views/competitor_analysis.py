"""The Competitors page and a competitor's detail page (Overview, Prompt gap, Their content,
Sources, Site audit)."""

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import CheapReadsMixin, DataForSEOThrottle, PollingThrottle

from ..models import AnalysisRun, Competitor
from ..models.prompts import AI_ENGINES
from ..services import competitor_audit, competitor_compare
from ..services.own_brand import is_own_brand
from ..services.prompt_kpis import DEFAULT_DAYS, window_for_days
from ._shared import _scoped_run
from .competitors import _owned_run


def _days(request) -> int | None:
    raw = request.query_params.get("days") or DEFAULT_DAYS
    try:
        return int(raw)
    except ValueError:
        return None


def _bad(detail: str) -> Response:
    return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)


def _rival(run: AnalysisRun, competitor_id: int) -> Competitor:
    """A competitor of this analysis; 404 for another brand's, or for the brand itself."""
    rival = get_object_or_404(Competitor, pk=competitor_id, analysis_run=run)
    if is_own_brand(rival.name or "", rival.url or "", run.brand_name or "", run.url or ""):
        get_object_or_404(Competitor, pk=None)
    return rival


class CompetitorSummaryView(APIView):
    """GET /runs/s/<slug>/competitor-summary/?days=30"""

    permission_classes = [AllowAny]  # access is decided by _scoped_run, like its siblings
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        days = _days(request)
        if days is None:
            return _bad("days must be a number.")
        return Response(competitor_compare.summary(run, window_for_days(days)))


class CompetitorCompareView(APIView):
    """GET /runs/s/<slug>/competitors/<id>/compare/?days=30&engine=chatgpt"""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug, competitor_id):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        days, engine = _days(request), request.query_params.get("engine") or None
        if days is None:
            return _bad("days must be a number.")
        if engine is not None and engine not in AI_ENGINES:
            return _bad("Unknown AI engine.")
        rival = _rival(run, competitor_id)
        return Response(competitor_compare.compare(run, rival, days, window_for_days(days), engine))


class CompetitorSourcesView(APIView):
    """GET /runs/s/<slug>/competitors/<id>/sources/: pages AI cited that name either brand."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug, competitor_id):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        return Response(competitor_audit.sources(run, _rival(run, competitor_id)))


class CompetitorSiteAuditView(CheapReadsMixin, APIView):
    """GET /runs/s/<slug>/competitors/<id>/site-audit/: both sites' saved pillars, free.
    POST: measure the competitor's site (paid lookups), only for the brand's owner."""

    permission_classes = [AllowAny]
    throttle_classes = [DataForSEOThrottle]

    def get(self, request, slug, competitor_id):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        return Response(competitor_audit.payload(run, _rival(run, competitor_id)))

    def post(self, request, slug, competitor_id):
        run, err = _owned_run(request, slug)
        if err is not None:
            return err
        rival = _rival(run, competitor_id)
        try:
            competitor_audit.start(run, rival)
        except competitor_audit.MonthlyLimitError:
            detail = "You have checked as many competitor websites as you can this month."
            return Response({"detail": detail}, status=status.HTTP_429_TOO_MANY_REQUESTS)
        return Response(competitor_audit.payload(run, rival), status=status.HTTP_202_ACCEPTED)
