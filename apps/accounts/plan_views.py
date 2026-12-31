"""GET /api/payments/plans/ - the plan ladder for the caller's kind of account."""

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.auth.identity import resolve_request_email
from core.permissions.throttling import PollingThrottle

from . import plan_catalogue, plan_products
from .models import AccountProfile
from .subscription_utils import get_account_type
from .work_email import is_work_email


def account_kind(email: str) -> str:
    """Agency or brand from the server's own profile row, otherwise brand for a work email, else individual."""
    account_type = get_account_type(email)
    if account_type == AccountProfile.AccountType.AGENCY:
        return plan_catalogue.AGENCY
    if account_type == AccountProfile.AccountType.BRAND:
        return plan_catalogue.BRAND
    return plan_catalogue.BRAND if is_work_email(email) else plan_catalogue.INDIVIDUAL


class PlanAvailabilityView(APIView):
    """Which plans are on sale, and in which currencies. Public, since the pricing page needs it
    before anyone signs in. It says which plans can be bought and never exposes a product id."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        return Response({"plans": plan_products.availability()})


class PlanCatalogueView(APIView):
    """Read-only. The kind is worked out on the server from the verified caller, never asked for."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        email, err = resolve_request_email(request, require_verified=True)
        if err is not None:
            return err
        return Response(plan_catalogue.catalogue_for(account_kind(email)))
