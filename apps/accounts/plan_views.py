"""GET /api/payments/plans/ - the plan ladder for the caller's kind of account."""

from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from core.auth.identity import resolve_request_email
from core.permissions.throttling import PollingThrottle

from . import plan_catalogue, plan_products
from .models import AccountProfile
from .work_email import is_work_email

_KIND_OF_TYPE = {
    AccountProfile.AccountType.AGENCY: plan_catalogue.AGENCY,
    AccountProfile.AccountType.BRAND: plan_catalogue.BRAND,
    AccountProfile.AccountType.INDIVIDUAL: plan_catalogue.INDIVIDUAL,
}


def account_kind(email: str) -> str:
    """The kind of account, which decides the plans it is offered and may buy.

    The type the account chose at sign-up, from the server's own profile row. An account from
    before there was a choice has no row: it is a brand on a work email, else an individual.
    An individual and a brand now have different Max plans, so the choice is never guessed
    for an account that made one.
    """
    normalized = (email or "").strip().lower()
    chosen = AccountProfile.objects.filter(email=normalized).values_list("account_type", flat=True).first()
    if chosen in _KIND_OF_TYPE:
        return _KIND_OF_TYPE[chosen]
    return plan_catalogue.BRAND if is_work_email(email) else plan_catalogue.INDIVIDUAL


def plan_refusal(email: str, plan: str) -> str | None:
    """Why this account may not buy this plan, or None when it may.

    Each kind of account buys from its own list. Without this an individual could buy an
    agency plan and get one brand for the price of five, and a brand could buy the
    individual Max at a tenth of its own.
    """
    kind = account_kind(email)
    if plan in {spec.key for spec in plan_catalogue.plans_for(kind)}:
        return None
    return f"This plan is not for {kind} accounts. Open Pricing to see the plans for your account."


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
