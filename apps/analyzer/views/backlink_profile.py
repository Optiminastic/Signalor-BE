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


class BacklinkExploreView(APIView):
    """GET /runs/s/<slug>/backlinks/explore/<section>/?domain=&<filters>&sort=&page= — one
    filtered, sorted page of Backlinks, Anchors, Referring domains or Indexed pages for
    the brand or a tracked competitor. Unknown filters are ignored; bad values are 400."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def get(self, request, slug, section):
        from ..services.backlink_explorer import QueryError, explore, parse_query

        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        domains, domain = _pick_domain(run, (request.query_params.get("domain") or "").strip())
        if domain is None:
            return Response({"detail": "Domain not found for this brand.", "code": "not_found"}, status=404)
        try:
            query = parse_query(section, request.query_params)
        except QueryError as exc:
            return Response({"detail": str(exc), "code": "bad_query"}, status=400)
        target = next(d for d in domains if d["domain"] == domain)
        try:
            return Response({"domains": domains, **explore(target, query)})
        except (DataForSEONotConfigured, DataForSEOError) as exc:
            return _upstream_error(exc)


class BacklinkCompareView(APIView):
    """GET /runs/s/<slug>/backlinks/compare/?domains=a,b — the brand against up to four of
    its tracked competitors (all tracked ones by default), plus the link gap."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def get(self, request, slug):
        from ..services.backlink_explorer import MAX_COMPARE, compare
        from ..services.backlink_profile import bare_domain, profile_domains

        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        domains = profile_domains(run)
        asked = {bare_domain(d) for d in (request.query_params.get("domains") or "").split(",") if d.strip()}
        picked = [d for d in domains if d["is_brand"] or not asked or d["domain"] in asked]
        try:
            return Response({"domains": domains, **compare(picked[:MAX_COMPARE])})
        except (DataForSEONotConfigured, DataForSEOError) as exc:
            return _upstream_error(exc)
