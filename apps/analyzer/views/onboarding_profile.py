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
from ..services.onboarding_profile import draft_profile, suggest_competitors
from ..services.onboarding_volume import prompt_volumes

NOT_FOUND = {"error": "Brand not found for this account."}


def _writable_org(request):
    """(org, None) for a brand the caller may change, else (None, error response)."""
    email, err = resolve_request_email(request)
    if err:
        return None, err
    org_id = str(request.data.get("org_id") or "")
    if not org_id.isdigit() or int(org_id) not in writable_org_ids(email):
        return None, Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
    org = Organization.objects.filter(pk=int(org_id)).first()
    if org is None or not org.url:
        return None, Response(NOT_FOUND, status=status.HTTP_404_NOT_FOUND)
    return org, None


class OnboardingBrandProfileView(APIView):
    """Reads the brand's site and Google results and returns a PENDING profile to review.

    Body: ``{"org_id": <brand created in the website step>}``. The caller must be able
    to change that brand (writable_org_ids), else 404 without saying whether it exists.
    ``profile`` is null when nothing could be read: the owner fills it in by hand.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request) -> Response:
        org, err = _writable_org(request)
        if err:
            return err
        profile = draft_profile(org, brand=org.name, url=org.url)
        return Response(
            {"slug": org.slug, "profile": BrandProfileSerializer(profile).data if profile else None}
        )


class OnboardingCompetitorsView(APIView):
    """Direct competitors for the brand in a market, suggested again when the owner picks one.

    Body: ``{"org_id": <id>, "market": "United States"}``. Same access rule as the profile
    draft. Returns ``{"competitors": [{name, url}]}`` (empty when the model fails).
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request) -> Response:
        org, err = _writable_org(request)
        if err:
            return err
        market = str(request.data.get("market") or "")[:60]
        about = str(request.data.get("about") or "")[:600]
        return Response({"competitors": suggest_competitors(org.name, org.url, about=about, market=market)})


class OnboardingPromptVolumeView(APIView):
    """Monthly Google searches for the prompts being reviewed.

    Body: ``{"org_id": <id>, "prompts": ["..."]}``. Same access rule as the profile draft,
    because each new list is a paid lookup. Returns ``{market, volumes: [{prompt, volume,
    keyword}]}``; ``volume`` is null when it couldn't be measured.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request) -> Response:
        org, err = _writable_org(request)
        if err:
            return err
        prompts = request.data.get("prompts")
        return Response(prompt_volumes(org, prompts if isinstance(prompts, list) else []))
