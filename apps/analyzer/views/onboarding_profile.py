"""POST /api/analyzer/onboarding/brand-profile/: draft the brand profile in onboarding."""

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.organizations.models import Organization
from apps.organizations.serializers import BrandProfileSerializer
from core.auth.identity import resolve_request_email
from core.permissions.throttling import ExpensiveThrottle

from ..access import writable_org_ids
from ..services.onboarding_profile import draft_profile

NOT_FOUND = {"error": "Brand not found for this account."}


class OnboardingBrandProfileView(APIView):
    """Reads the brand's site and Google results and returns a PENDING profile to review.

    Body: ``{"org_id": <brand created in the website step>}``. The caller must be able
    to change that brand (writable_org_ids), else 404 without saying whether it exists.
    ``profile`` is null when nothing could be read: the owner fills it in by hand.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request) -> Response:
        email, err = resolve_request_email(request)
        if err:
            return err
        org_id = str(request.data.get("org_id") or "")
        if not org_id.isdigit() or int(org_id) not in writable_org_ids(email):
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        org = Organization.objects.filter(pk=int(org_id)).first()
        if org is None or not org.url:
            return Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
        profile = draft_profile(org, brand=org.name, url=org.url)
        return Response(
            {"slug": org.slug, "profile": BrandProfileSerializer(profile).data if profile else None}
        )
