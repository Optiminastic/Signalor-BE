"""Competitor CRUD for a run."""

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db.models import F
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.auth.identity import resolve_request_email
from core.permissions.throttling import (
    CheapReadsMixin,
    ExpensiveThrottle,
)

from ..access import caller_owns_run
from ..models import (
    AnalysisRun,
    Competitor,
    CompetitorChoice,
)
from ..services import competitor_choices
from ..services.own_brand import brand_key

NOT_FOUND = {"error": "Project not found."}


def _owned_run(request, slug: str) -> tuple[AnalysisRun | None, Response | None]:
    """The run behind ``slug`` if the signed-in caller may change it; else a 404 (no
    hint that the run exists) or the identity error."""
    email, err = resolve_request_email(request)
    if err:
        return None, err
    run = AnalysisRun.objects.filter(slug=slug).select_related("organization").first()
    if run is None or not caller_owns_run(email, run):
        return None, Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
    return run, None


def _clean_url(raw: str) -> str | None:
    """A competitor website as https://domain[/path]; None when it is not a valid public URL."""
    value = raw.strip()
    if not value:
        return None
    if "://" not in value:
        value = f"https://{value}"
    try:
        URLValidator(schemes=["http", "https"])(value)
    except ValidationError:
        return None
    return value[:2048]


class CompetitorListCreateView(CheapReadsMixin, APIView):
    """GET/POST /api/analyzer/runs/s/<slug>/competitors/"""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def get(self, request, slug):
        from django.shortcuts import get_object_or_404

        run = get_object_or_404(AnalysisRun, slug=slug)
        from ..serializers import CompetitorSerializer
        from ..services.own_brand import is_own_brand

        competitors = [
            c
            for c in run.competitors.all().order_by(F("relevance_score").desc(nulls_last=True), "id")
            if not is_own_brand(c.name or "", c.url or "", run.brand_name or "", run.url or "")
        ]
        return Response(CompetitorSerializer(competitors, many=True).data)

    def post(self, request, slug):
        """Add a competitor to this analysis and to the brand's own list (kept on re-analysis)."""
        run, err = _owned_run(request, slug)
        if err:
            return err
        name = str(request.data.get("name", "")).strip()[:255]
        url = _clean_url(str(request.data.get("url", "")))
        if not name or url is None:
            return Response(
                {"error": "Enter the competitor's name and a valid website."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        key = brand_key(name)
        if any(brand_key(c.name or "") == key for c in run.competitors.all()):
            return Response({"error": f"{name} is already a competitor."}, status=status.HTTP_409_CONFLICT)
        competitor = run.competitors.create(name=name, url=url)
        competitor_choices.record(run.organization, name, url, CompetitorChoice.Choice.ADDED)
        from ..serializers import CompetitorSerializer

        return Response(CompetitorSerializer(competitor).data, status=status.HTTP_201_CREATED)


class CompetitorDetailView(APIView):
    """PATCH/DELETE /api/analyzer/runs/s/<slug>/competitors/<id>/ (the brand's owner only)."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def patch(self, request, slug, competitor_id):
        from django.shortcuts import get_object_or_404

        run, err = _owned_run(request, slug)
        if err:
            return err
        competitor = get_object_or_404(Competitor, pk=competitor_id, analysis_run=run)
        if "name" in request.data:
            competitor.name = str(request.data["name"]).strip()[:255] or competitor.name
        if "url" in request.data:
            url = _clean_url(str(request.data["url"]))
            if url is None:
                return Response({"error": "Enter a valid website."}, status=status.HTTP_400_BAD_REQUEST)
            competitor.url = url
        competitor.save(update_fields=["name", "url"])
        from ..serializers import CompetitorSerializer

        return Response(CompetitorSerializer(competitor).data)

    def delete(self, request, slug, competitor_id):
        """Remove a competitor now and from every later analysis of this brand."""
        from django.shortcuts import get_object_or_404

        run, err = _owned_run(request, slug)
        if err:
            return err
        competitor = get_object_or_404(Competitor, pk=competitor_id, analysis_run=run)
        competitor_choices.record(
            run.organization, competitor.name or "", competitor.url or "", CompetitorChoice.Choice.REMOVED
        )
        competitor.delete()
        return Response(status=status.HTTP_204_NO_CONTENT)
