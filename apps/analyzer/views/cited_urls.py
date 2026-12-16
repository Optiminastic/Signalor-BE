"""GET /runs/s/<slug>/cited-urls/?days=30: the pages AI answers cite for a brand."""

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import PollingThrottle

from ..services.cited_urls import cited_urls
from ..services.prompt_kpis import DEFAULT_DAYS, MAX_DAYS, window_for_days
from ._shared import _scoped_run


def _days(params) -> int | None:
    """The period in days (1-365, default 30), or None when it isn't a valid number."""
    raw = params.get("days", str(DEFAULT_DAYS))
    if not raw.isdigit() or not 1 <= int(raw) <= MAX_DAYS:
        return None
    return int(raw)


class CitedUrlsView(APIView):
    """Each page cited in the brand's tracked AI answers in the last `days`: whose page
    it is, how often and by which engines and prompts, and whether that rose, fell, is
    new or was lost against the previous period. Formulas: services/cited_urls.py."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err:
            return err
        days = _days(request.query_params)
        if days is None:
            return Response(
                {"error": f"days must be a whole number from 1 to {MAX_DAYS}"},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return Response({"days": days, **cited_urls(run, window_for_days(days))})
