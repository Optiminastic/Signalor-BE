"""The Overview's KPIs, from the live prompt-tracking data, in one request."""

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import PollingThrottle

from ..models import PromptResult
from ..services.prompt_kpis import DEFAULT_DAYS, MAX_DAYS, prompt_kpis, window_for_days
from ..services.run_scoring import score_payload
from ._shared import _scoped_run

ENGINES = {value for value, _label in PromptResult.Engine.choices}


def _filters(params) -> tuple[int, list[str] | None, str | None]:
    """(days, engines, error). days: 1-365 (default 30); engines: comma-separated names."""
    raw_days = params.get("days", str(DEFAULT_DAYS))
    if not raw_days.isdigit() or not 1 <= int(raw_days) <= MAX_DAYS:
        return 0, None, f"days must be a whole number from 1 to {MAX_DAYS}"
    engines = [e.strip().lower() for e in params.get("engines", "").split(",") if e.strip()]
    unknown = sorted(set(engines) - ENGINES)
    if unknown:
        return 0, None, f"unknown engines: {', '.join(unknown)}"
    return int(raw_days), engines or None, None


class OverviewKpisView(APIView):
    """GET /runs/s/<slug>/kpis/?days=30&engines=chatgpt,gemini

    AI visibility, share of voice, citation share and sentiment from the brand's
    tracked AI answers in the date range and engine filter, each compared with the
    same prompts over the previous period of equal length; AI traffic from GA4; and
    the Signalor score. Formulas: services/prompt_kpis.py."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err:
            return err
        days, engines, error = _filters(request.query_params)
        if error:
            return Response({"error": error}, status=status.HTTP_400_BAD_REQUEST)
        return Response({**prompt_kpis(run, window_for_days(days), engines), "score": score_payload(run)})
