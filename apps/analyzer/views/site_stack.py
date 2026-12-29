"""POST /api/analyzer/onboarding/site-stack/: what a website is built with."""

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.auth.identity import resolve_request_email
from core.permissions.throttling import SiteStackThrottle

from ..services.site_stack import site_stack

MAX_URL = 500


class OnboardingSiteStackView(APIView):
    """Body: ``{"url": "acme.com"}``. Returns ``{"stack": "Shopify", "found": true}``; the
    stack is ``""`` when unsure.

    Runs before the brand exists, so there is no brand to scope to: any signed-in caller
    may ask about a public website. Nothing is saved.
    """

    permission_classes = [AllowAny]
    throttle_classes = [SiteStackThrottle]

    def post(self, request) -> Response:
        _, err = resolve_request_email(request, require_verified=True)
        if err:
            return err
        return Response(site_stack(str(request.data.get("url") or "")[:MAX_URL].strip()))
