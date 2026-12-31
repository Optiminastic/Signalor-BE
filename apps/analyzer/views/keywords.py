"""Onboarding keyword suggestions: Google search keywords to track for a new brand."""

import logging

from django.db import transaction
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.permissions.middleware import _client_ip
from core.permissions.throttling import ExpensiveThrottle

from ..onboarding_security import verify_token as _verify_onboarding_token
from ..pipeline.brand_keywords import normalize_keywords
from ..services import keyword_ranks
from ._shared import _scoped_run
from .onboarding_profile import _writable_org
from .prompts import _approved_profile_context, site_snapshot

logger = logging.getLogger("apps")

SUGGESTED_KEYWORDS = 10


class SuggestKeywordsView(APIView):
    """POST /api/analyzer/suggest-keywords/ - AI-suggested search keywords for onboarding.

    Gated by an onboarding token exactly like generate-prompts: a fresh IP must
    pass the throttled onboarding-start round-trip before it can spend a model call.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request):
        client_ip = _client_ip(request)
        ok, reason = _verify_onboarding_token(request.headers.get("X-Onboarding-Token", ""), client_ip)
        if not ok:
            logger.info("suggest_keywords token_reject ip=%s reason=%s", client_ip, reason)
            return Response(
                {"detail": "Onboarding token required.", "reason": reason},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        brand_name = str(request.data.get("brand_name", "")).strip()
        brand_url = str(request.data.get("brand_url", "")).strip()
        if not brand_name:
            return Response({"error": "brand_name required."}, status=status.HTTP_400_BAD_REQUEST)

        from ..pipeline.brand_keywords import generate_brand_keywords

        page_content, meta_description = site_snapshot(brand_url)
        try:
            keywords = generate_brand_keywords(
                brand_name,
                brand_url,
                count=SUGGESTED_KEYWORDS,
                page_content=page_content,
                meta_description=meta_description,
                **_approved_profile_context(request),
            )
        except Exception as exc:
            logger.warning("Suggest keywords failed: %s", exc)
            keywords = []
        # An empty list is an honest answer: the step then asks the user to type their own.
        return Response({"keywords": keywords})


class OnboardingKeywordsView(APIView):
    """POST /api/analyzer/onboarding/keywords/ - save the keywords the owner chose.

    Body: ``{"org_id": <id>, "keywords": ["..."]}``. Same access rule as the profile
    draft (``_writable_org``). The list replaces any earlier one for the brand, so
    saving twice, or going back and editing, never leaves stale keywords behind.
    """

    permission_classes = [AllowAny]

    def post(self, request) -> Response:
        org, err = _writable_org(request)
        if err:
            return err
        raw = request.data.get("keywords")
        if not isinstance(raw, list):
            return Response({"error": "keywords must be a list."}, status=status.HTTP_400_BAD_REQUEST)
        keywords = normalize_keywords(raw)
        with transaction.atomic():
            org.keywords.exclude(keyword__in=keywords).delete()
            for keyword in keywords:
                org.keywords.get_or_create(keyword=keyword)
        return Response({"keywords": keywords})


def _keywords_payload(org) -> Response:
    rows = keyword_ranks.keyword_rows(org)
    return Response({"keywords": rows, "summary": keyword_ranks.summarize(rows)})


class KeywordRanksView(APIView):
    """GET/POST/DELETE /api/analyzer/runs/s/<slug>/keywords/ - the brand's tracked keywords.

    GET lists each keyword with its Google position and the change since the last check.
    POST ``{"keyword": "..."}`` starts tracking one, DELETE ``{"keyword": "..."}`` stops and
    drops its history. Access follows the run slug like every other dashboard route.
    """

    permission_classes = [AllowAny]

    def _org(self, request, slug):
        run, err = _scoped_run(request, slug)
        if err:
            return None, err
        if run.organization is None:
            return None, Response({"error": "Brand not found."}, status=status.HTTP_404_NOT_FOUND)
        return run.organization, None

    def get(self, request, slug):
        org, err = self._org(request, slug)
        return err or _keywords_payload(org)

    def post(self, request, slug):
        org, err = self._org(request, slug)
        if err:
            return err
        if keyword_ranks.add_keyword(org, request.data.get("keyword", "")) is None:
            return Response(
                {"error": f"Enter a keyword. You can track up to {keyword_ranks.MAX_TRACKED}."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        return _keywords_payload(org)

    def delete(self, request, slug):
        org, err = self._org(request, slug)
        if err:
            return err
        keyword = " ".join(str(request.data.get("keyword", "")).lower().split())
        org.keywords.filter(keyword=keyword).delete()
        return _keywords_payload(org)


class KeywordRanksRefreshView(KeywordRanksView):
    """POST /api/analyzer/runs/s/<slug>/keywords/refresh/ - check Google now.

    Skipped, returning the saved rows, when every keyword was checked within the last hour.
    """

    throttle_classes = [ExpensiveThrottle]

    def get(self, request, slug):
        return Response(status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def delete(self, request, slug):
        return Response(status=status.HTTP_405_METHOD_NOT_ALLOWED)

    def post(self, request, slug):
        org, err = self._org(request, slug)
        if err:
            return err
        if keyword_ranks.needs_refresh(org):
            keyword_ranks.refresh_keywords(org)
        return _keywords_payload(org)
