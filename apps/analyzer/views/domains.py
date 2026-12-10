"""Cited sites by type (scoped to the caller's brand):
GET runs/s/<slug>/domains/ - in answers that name the brand (Overview, Domain analysis);
GET runs/s/<slug>/cited-domains/ - in every AI answer (Signals, Market Intel)."""

from __future__ import annotations

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import PollingThrottle

from ..services.domain_categories import domain_analysis, market_citations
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


class CitedDomainsView(APIView):
    """Every domain cited in the AI answers to the brand's tracked prompts, whether or not
    they name the brand, with citations, those in answers naming it, and category."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        return Response(market_citations(run))
