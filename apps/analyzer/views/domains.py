"""GET runs/s/<slug>/domains/ - Domain analysis: cited sites by type (scoped)."""

from __future__ import annotations

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import PollingThrottle

from ..services.domain_categories import domain_analysis
from ._shared import _scoped_run


class DomainAnalysisView(APIView):
    """Every domain cited in answers that name the brand, with its citation count and
    category (null while it is still being classified, in the background)."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        return Response(domain_analysis(run))
