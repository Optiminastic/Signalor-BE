"""What a Site Audit analysis produced: the Overview, and CodoSEO's crawl (docs/site-audit/PLAN.md)."""

from __future__ import annotations

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import PollingThrottle

from ..models import AnalysisRun


def _without_details(site_audit: dict | None) -> dict | None:
    """The Overview alone: full engine results are served by their own endpoints."""
    if site_audit is None:
        return None
    return {k: v for k, v in site_audit.items() if k != "details"}


class SiteAuditOverviewView(APIView):
    """GET runs/s/<slug>/site-audit/: the run's Site Audit Overview and its progress.

    Same access rule as runs/s/<slug>/ (AnalysisRunBySlugView): the run's random slug is
    the capability, so this returns nothing that endpoint does not already expose.
    Only the stored Overview JSON and status columns are read, never llm_logs.
    """

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug: str) -> Response:
        run = (
            AnalysisRun.objects.filter(slug=slug)
            .select_related("score")
            .only("status", "progress", "phase", "site_audit", "error_message", "updated_at", "score__value")
            .first()
        )
        if run is None:
            return Response({"error": "Project not found."}, status=status.HTTP_404_NOT_FOUND)
        saved = getattr(run, "score", None)  # RunScore; missing until the run is scored
        return Response(
            {
                "status": run.status,
                "progress": run.progress,
                "phase": run.phase,
                "score": saved.value if saved is not None else None,
                "error": run.error_message if run.status == AnalysisRun.Status.FAILED else "",
                "overview": _without_details(run.site_audit),
                "updated_at": run.updated_at,
            }
        )


# Engines whose full results have their own endpoint: runs/s/<slug>/site-audit/<engine>/.
DETAIL_ENGINES = ("codoseo", "geo")


class SiteAuditDetailView(APIView):
    """GET runs/s/<slug>/site-audit/<engine>/: one engine's full results for its tab.

    codoseo: the crawl for Website > Health. geo: AI readiness for Website > Crawlers.
    Same access rule as the Overview above. The value is null when the run did not use the
    Site Audit or that engine did not finish.
    """

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug: str, engine: str) -> Response:
        if engine not in DETAIL_ENGINES:
            return Response({"error": "Not found."}, status=status.HTTP_404_NOT_FOUND)
        run = AnalysisRun.objects.filter(slug=slug).only("site_audit").first()
        if run is None:
            return Response({"error": "Project not found."}, status=status.HTTP_404_NOT_FOUND)
        details = (run.site_audit or {}).get("details") or {}
        return Response({engine: details.get(engine)})
