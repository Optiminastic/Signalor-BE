"""The tracker's HTTP surface: the script, the public collect endpoint, and the
brand's own tracker settings."""

from __future__ import annotations

from pathlib import Path

from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.analyzer.views._shared import _scoped_run
from apps.signals.models import TrackerSite
from core.permissions.throttling import PollingThrottle

from . import privacy
from .ingest import Client, allowed_origin, host_of, record
from .payload import BadPayload, parse_batch
from .server import parse_server_batch, record_server, server_token, site_for_token
from .throttles import CollectIPThrottle, CollectSiteThrottle, ServerCollectThrottle

SCRIPT = (Path(__file__).resolve().parent.parent / "static" / "signals" / "signalor.js").read_text(
    encoding="utf-8"
)
SCRIPT_CACHE_SECONDS = 3600


def _client(request) -> Client:
    meta = request.META
    origin = meta.get("HTTP_ORIGIN") or meta.get("HTTP_REFERER") or ""
    return Client(
        ip=CollectIPThrottle().get_ident(request) or "",
        user_agent=meta.get("HTTP_USER_AGENT", "")[:512],
        country=privacy.country(meta.get("HTTP_CF_IPCOUNTRY", "")),
        origin_host=host_of(origin),
    )


class CollectView(APIView):
    """POST /api/signals/collect/ - events from the script on a brand's site.

    Public and hostile by assumption. A wrong key, origin or a bot gets the same 204
    as a real visitor, so the endpoint never confirms which keys exist. Malformed or
    oversize bodies get 400; over the rate limits, 429 with Retry-After.
    """

    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [CollectIPThrottle, CollectSiteThrottle]
    parser_classes: list = []  # the raw body is read and validated by parse_batch

    def post(self, request):
        try:
            batch = parse_batch(request.body)
        except BadPayload:
            return Response(status=status.HTTP_400_BAD_REQUEST)
        client = _client(request)
        site = (
            TrackerSite.objects.select_related("organization").filter(key=batch.site, is_active=True).first()
        )
        if site and allowed_origin(site, client.origin_host) and not privacy.is_bot(client.user_agent):
            record(site, batch, client, timezone.now())
        return Response(status=status.HTTP_204_NO_CONTENT)


class ServerCollectView(APIView):
    """POST /api/signals/server/collect/ - pageviews, orders and crawler hits from a
    Next.js site's server (middleware and order-success page), with the secret server
    token as a Bearer token. Server-reported orders are verified."""

    authentication_classes: list = []
    permission_classes = [AllowAny]
    throttle_classes = [ServerCollectThrottle]
    parser_classes: list = []

    def post(self, request):
        token = request.META.get("HTTP_AUTHORIZATION", "").removeprefix("Bearer ").strip()
        site = site_for_token(token)
        if site is None:
            return Response({"detail": "Invalid server token."}, status=status.HTTP_401_UNAUTHORIZED)
        try:
            batch = parse_server_batch(request.body)
        except BadPayload:
            return Response(status=status.HTTP_400_BAD_REQUEST)
        record_server(site, batch, timezone.now())
        return Response(status=status.HTTP_204_NO_CONTENT)


class ScriptView(APIView):
    """GET /api/signals/s.js - the tracker script, cached for an hour."""

    authentication_classes: list = []
    permission_classes = [AllowAny]

    def get(self, request):
        response = HttpResponse(SCRIPT, content_type="application/javascript; charset=utf-8")
        response["Cache-Control"] = f"public, max-age={SCRIPT_CACHE_SECONDS}"
        return response


class TrackerSettingsView(APIView):
    """GET /api/signals/runs/s/<slug>/tracker/ - the brand's site key and install
    snippet, and whether events are arriving. Creates the tracker on first use.
    Scoped like every run endpoint."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err is not None:
            return err
        if run.organization is None:
            return Response({"detail": "Run has no organization."}, status=status.HTTP_400_BAD_REQUEST)
        site, _ = TrackerSite.objects.get_or_create(organization=run.organization)
        src = request.build_absolute_uri("/api/signals/s.js")
        return Response(
            {
                "site_key": site.key,
                "script_tag": f'<script defer src="{src}" data-site="{site.key}"></script>',
                # Secret: for the site's server (SIGNALOR_SERVER_TOKEN), never its pages.
                "server_token": server_token(site),
                "server_collect_url": request.build_absolute_uri("/api/signals/server/collect/"),
                "server_pageviews": site.server_pageviews_at is not None,
                "domains": [host_of(run.organization.url or ""), *site.extra_domains],
                "active": site.is_active,
                "receiving": site.first_event_at is not None,
                "first_event_at": site.first_event_at,
                "last_event_at": site.last_event_at,
            }
        )
