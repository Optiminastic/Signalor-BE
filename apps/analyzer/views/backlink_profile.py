"""The customer Backlinks > Profile tab: backlink numbers for the brand and its competitors."""

import logging

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.integrations.services.dataforseo import DataForSEOError, DataForSEONotConfigured
from core.permissions.throttling import ExpensiveThrottle

from ._shared import _scoped_run

logger = logging.getLogger(__name__)


def _pick_domain(run, requested: str):
    """(domains, chosen) — the chosen domain must be the brand's or a tracked competitor's,
    so a caller can never spend the brand's DataForSEO budget on an arbitrary site."""
    from ..services.backlink_profile import bare_domain, profile_domains

    domains = profile_domains(run)
    allowed = {d["domain"] for d in domains}
    wanted = bare_domain(requested) if requested else (domains[0]["domain"] if domains else "")
    return domains, (wanted if wanted in allowed else None)


def _upstream_error(exc: Exception) -> Response:
    if isinstance(exc, DataForSEONotConfigured):
        return Response({"detail": "Backlink data is not set up yet.", "code": "not_configured"}, status=503)
    logger.warning("backlink-profile: DataForSEO failed: %s", exc)
    return Response({"detail": "Backlink data is unavailable right now.", "code": "upstream"}, status=502)


class BacklinkProfileView(APIView):
    """GET /runs/s/<slug>/backlinks/profile/?domain= — headline numbers and 12 months of
    history for the brand (default) or one of its tracked competitors."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def get(self, request, slug):
        from ..services.backlink_profile import get_overview

        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        domains, domain = _pick_domain(run, (request.query_params.get("domain") or "").strip())
        if domain is None:
            return Response({"detail": "Domain not found for this brand.", "code": "not_found"}, status=404)
        try:
            overview = get_overview(domain)
        except (DataForSEONotConfigured, DataForSEOError) as exc:
            return _upstream_error(exc)
        return Response({"domains": domains, **overview})


class BacklinkProfileTableView(APIView):
    """GET /runs/s/<slug>/backlinks/profile/table/?domain=&tab=domains|links|pages — the top
    100 referring domains, links or linked pages for an allowed domain."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def get(self, request, slug):
        from ..services.backlink_profile import TABLE_KINDS, get_table

        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        kind = request.query_params.get("tab") or "domains"
        if kind not in TABLE_KINDS:
            return Response({"detail": "Unknown table.", "code": "bad_tab"}, status=400)
        _, domain = _pick_domain(run, (request.query_params.get("domain") or "").strip())
        if domain is None:
            return Response({"detail": "Domain not found for this brand.", "code": "not_found"}, status=404)
        try:
            return Response(get_table(domain, kind))
        except (DataForSEONotConfigured, DataForSEOError) as exc:
            return _upstream_error(exc)
