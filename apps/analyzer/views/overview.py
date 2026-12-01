"""The Overview's five KPI numbers in one request."""

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import PollingThrottle

from ..services.overview_kpis import overview_kpis
from ..services.run_scoring import score_payload
from ._shared import _scoped_run


class OverviewKpisView(APIView):
    """GET /runs/s/<slug>/kpis/

    AI visibility, share of voice, citation share and sentiment for this analysis,
    each with the previous analysis's value and the change, plus AI traffic from
    Google Analytics, and the Signalor score (services/score_engine.py).
    Formulas: apps/analyzer/services/overview_kpis.py."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err:
            return err
        return Response({**overview_kpis(run), "score": score_payload(run)})
