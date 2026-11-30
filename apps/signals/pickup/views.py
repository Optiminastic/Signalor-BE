"""GET runs/s/<slug>/pickup/ - the brand's measured AI pickup forecast (scoped)."""

from __future__ import annotations

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.signals.scoping import org_for
from core.permissions.throttling import PollingThrottle

from .service import MAX_PATHS, pickup_for

MAX_PATH_CHARS = 512


def _paths(raw: str) -> list[str]:
    """Untrusted ?paths=/a,/b: at most MAX_PATHS, each a site path."""
    out = []
    for p in (raw or "").split(","):
        p = p.strip()[:MAX_PATH_CHARS]
        if p.startswith("/") and p not in out:
            out.append(p)
    return out[:MAX_PATHS]


class PickupForecastView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        _run, org, err = org_for(request, slug)
        if err is not None:
            return err
        return Response(pickup_for(org, _paths(request.query_params.get("paths", ""))))
