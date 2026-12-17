"""Connect or disconnect a blog for Content articles (Webflow, Wix, HubSpot, Ghost).

Only the brand's owner or an agency admin (``_brand_run(write=True)``). Keys are
never returned; only their last 4 characters.
"""

from __future__ import annotations

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.throttling import ExpensiveThrottle

from .draft_views import _brand_run
from .services import blog_connections
from .services.blog_connections import ConnectError, ConnectRequest

FIELD_MAX = 500


def _text(data, name: str) -> str:
    return str(data.get(name) or "")[:FIELD_MAX]


class BlogConnectView(APIView):
    """POST runs/s/<slug>/content/publish/connect/ {platform, key, site?, choice?}

    200 with the saved name; 409 with ``choices`` when the account has several blogs."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        data = request.data
        req = ConnectRequest(
            platform=_text(data, "platform"),
            key=str(data.get("key") or "")[: blog_connections.KEY_MAX + 1],
            site=_text(data, "site"),
            choice=_text(data, "choice"),
        )
        try:
            saved = blog_connections.connect(run.organization, req)
        except ConnectError as exc:
            body = {"detail": str(exc)}
            if exc.choices:
                body["choices"] = exc.choices
            return Response(body, status=exc.status)
        return Response(saved)


class BlogDisconnectView(APIView):
    """DELETE runs/s/<slug>/content/publish/connect/<platform>/"""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def delete(self, request, slug, platform):
        run, _, err = _brand_run(request, slug, write=True)
        if err:
            return err
        if not blog_connections.disconnect(run.organization, platform):
            return Response({"detail": "That blog isn't connected."}, status=404)
        return Response(status=204)
