"""The Settings pages' own endpoints. Always the verified caller's account; no email parameter."""

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.auth.identity import resolve_request_email
from core.permissions.throttling import PollingThrottle

from . import email_prefs
from .ai_usage import ai_usage_by_day
from .settings_data import brands_detail, usage_detail


class UsageDetailView(APIView):
    """GET /api/payments/usage/detail/ - the analyses and AI answers behind the usage totals."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        email, err = resolve_request_email(request, require_verified=True)
        return err or Response(usage_detail(email))


class AIUsageView(APIView):
    """GET /api/payments/usage/ai/ - the account's AI usage in tokens, per day and job."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        email, err = resolve_request_email(request, require_verified=True)
        return err or Response(ai_usage_by_day(email))


class AccountBrandsView(APIView):
    """GET /api/account/brands/ - each owned brand with its usage and setup."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        email, err = resolve_request_email(request, require_verified=True)
        return err or Response({"brands": brands_detail(email)})


class EmailPreferencesView(APIView):
    """GET/PATCH /api/account/emails/ - the report emails the caller wants."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        email, err = resolve_request_email(request, require_verified=True)
        return err or Response({"emails": email_prefs.payload(email)})

    def patch(self, request):
        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err
        choices = {k: request.data[k] for k in email_prefs.KINDS if k in request.data}
        if not choices or not all(isinstance(v, bool) for v in choices.values()):
            return Response({"error": "Send true or false for an email."}, status=status.HTTP_400_BAD_REQUEST)
        email_prefs.set_choices(email, choices)
        return Response({"emails": email_prefs.payload(email)})
