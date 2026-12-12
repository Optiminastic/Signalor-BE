"""GET /api/payments/credits/ — the caller's own credit balance and history."""

from django.conf import settings
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.auth.identity import resolve_request_email
from core.permissions.throttling import PollingThrottle

from . import credits


class CreditBalanceView(APIView):
    """Read-only. The wallet is always the verified caller's own; no email parameter."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        email, err = resolve_request_email(request, require_verified=True)
        if err is not None:
            return err
        return Response(
            {
                "balance": credits.balance(email),
                "credit_value_inr": settings.CREDIT_VALUE_INR,
                "history": credits.history(email, limit=50),
            }
        )
