import hashlib
import hmac
import json
import logging
import os
import time
from datetime import timedelta

from django.conf import settings
from django.http import HttpResponse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from dodopayments import AuthenticationError, PermissionDeniedError
from rest_framework import status
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.organizations.exceptions import OrganizationDeletionBlocked
from apps.partners.services import get_active_attribution
from apps.referrals.models import Referral
from core.auth.identity import resolve_request_email, verified_email
from core.permissions.throttling import PollingThrottle

from . import plan_products, result_access
from .billing_emails import send_billing_emails
from .brand_quota import (
    AGENCY_PLAN,
    BRANDS_METADATA_KEY,
    DEFAULT_BRAND_QUOTA,
    brands_from_payload,
    clamp_brand_quantity,
)
from .delete_code_responses import code_problem
from .delete_codes import ACCOUNT_PURPOSE
from .dodo_env import (
    dodo_live_mode_enabled,
    dodo_mode_public,
    normalized_dodo_api_key,
)
from .dodo_invoice import (
    extract_payment_id_from_webhook,
    list_payments_for_subscription,
    retrieve_payment,
)
from .invoice_pdf import resolve_invoice_pdf
from .models import AGENCY_MAX_PROJECTS, PLAN_LIMITS, InvoiceRecord, Subscription
from .subscription_utils import (
    effective_max_projects,
    get_account_type,
    is_free_email,
    is_internal_email,
)
from .trial import (
    TRIAL_METADATA_KEY,
    TRIAL_METADATA_VALUE,
    is_trial_start,
    payment_amount,
    period_end,
    trial_days_for,
)
from .work_email import is_work_email


def _dodo_opposite_mode_hint() -> str:
    """
    If checkout failed with 401 in the configured mode, probe the other Dodo environment
    with the same key (read-only products.list). When that succeeds, tell the user to flip
    DODO_LIVE_MODE — common misconfiguration (test key + live mode).
    """
    from dodopayments import AuthenticationError, DodoPayments

    key = normalized_dodo_api_key()
    if not key:
        return ""
    try:
        if dodo_live_mode_enabled():
            alt = DodoPayments(bearer_token=key, environment="test_mode")
            next(iter(alt.products.list(page_size=1)), None)
            return (
                " This key works in Dodo TEST mode. Set DODO_LIVE_MODE=false and use "
                "product ids from the Test dashboard (or switch to a Live secret key)."
            )
        alt = DodoPayments(bearer_token=key, environment="live_mode")
        next(iter(alt.products.list(page_size=1)), None)
        return (
            " This key works in Dodo LIVE mode. Set DODO_LIVE_MODE=true and use "
            "product ids from the Live dashboard (or switch to a Test secret key)."
        )
    except AuthenticationError:
        return ""
    except Exception:
        return ""


logger = logging.getLogger("apps")

FRONTEND_URL = os.getenv("FRONTEND_BASE_URL", "http://localhost:3000").rstrip("/")

# Plans a customer can buy without talking to sales: one brand, one agency.
SELLABLE_PLANS = ("starter", "agency", *plan_products.PAID_PLAN_KEYS)
# Every plan key the webhook will accept from Dodo metadata. Wider than
# SELLABLE_PLANS so renewals on retired tiers keep resolving.
KNOWN_PLANS = ("starter", "agency", "pro", "business", *plan_products.PAID_PLAN_KEYS)


def _new_plan_product(email: str, plan: str, country: str, currency: str) -> tuple[str, Response | None]:
    """The Dodo product for a plan of the Basic / Plus / Max ladder, or the error to send back.

    A plan is sold only in a currency it has a product for, so one with no product set is
    "not on sale yet" and nobody is sent to a checkout for it.
    """
    if plan in plan_products.AGENCY_PLAN_KEYS and not is_work_email(email):
        message = "Agency plans need a work email address."
        return "", Response({"error": message}, status=status.HTTP_403_FORBIDDEN)
    product_id = plan_products.product_id_for(plan, plan_products.currency_for(country, currency))
    if not product_id:
        message = "This plan is not on sale yet."
        return "", Response({"error": message}, status=status.HTTP_400_BAD_REQUEST)
    return product_id, None


def _get_dodo():
    """Initialize Dodo Payments client (official SDK uses environment= test_mode | live_mode)."""
    from dodopayments import DodoPayments

    key = normalized_dodo_api_key()
    if not key:
        return None
    environment = "live_mode" if dodo_live_mode_enabled() else "test_mode"
    return DodoPayments(bearer_token=key, environment=environment)


class CreateCheckoutSessionView(APIView):
    """POST /api/payments/create-checkout/"""

    permission_classes = [AllowAny]

    def post(self, request):
        # Checkout used to read the body email directly and then persist
        # ``Subscription.plan`` from it, so an unauthenticated caller could
        # rewrite any paying customer's plan (e.g. an active "business" row
        # down to "starter", dropping them from 200 tracked prompts to 10).
        # Resolve through the same identity seam as the other account writers:
        # a JWT caller is pinned to their verified address, and flipping
        # REQUIRE_VERIFIED_IDENTITY closes the legacy body-email path here too.
        email, err = resolve_request_email(request)
        if err:
            return err
        claimed = (request.data.get("email") or "").lower().strip()
        if verified_email(request) and claimed and claimed != email:
            return Response(
                {"error": "Cannot start checkout for another account."},
                status=status.HTTP_403_FORBIDDEN,
            )

        plan = request.data.get("plan", "starter").lower().strip()
        # Customer country / currency hints — used to pre-fill the billing
        # address so Dodo defaults to the right currency at checkout (instead
        # of the United States / USD). Currency only takes effect on products
        # that have Adaptive Pricing enabled in the Dodo dashboard.
        country_raw = (request.data.get("country") or "").strip().upper()
        currency_raw = (request.data.get("currency") or "").strip().upper()
        # Affiliate code captured client-side in localStorage. An existing user
        # who clicked a creator link won't have a PartnerAttribution row yet
        # (those are only minted at signup) — record one now so the discount
        # auto-applies below and the webhook can credit the partner.
        partner_code = (request.data.get("partner_code") or "").strip().upper()

        # Exactly two plans are sold self-serve: "starter" (brand) and "agency".
        # "pro"/"business" are retired from sale but kept as plan keys so existing
        # subscriber rows still resolve limits; Enterprise goes through Contact
        # Sales. None of those get a Dodo checkout here.
        if plan not in SELLABLE_PLANS:
            return Response({"error": "Invalid plan."}, status=status.HTTP_400_BAD_REQUEST)

        ladder_plan = plan in plan_products.PAID_PLAN_KEYS
        ladder_product = ""
        if ladder_plan:
            ladder_product, product_error = _new_plan_product(email, plan, country_raw, currency_raw)
            if product_error is not None:
                return product_error

        dodo = _get_dodo()
        if not dodo:
            return Response(
                {"error": "Payment system not configured."}, status=status.HTTP_500_INTERNAL_SERVER_ERROR
            )

        product_map = {
            "starter": os.getenv("DODO_PRODUCT_ID_STARTER", os.getenv("DODO_PRODUCT_ID", "")).strip(),
            "agency": os.getenv("DODO_PRODUCT_ID_AGENCY", "").strip(),
            "pro": os.getenv("DODO_PRODUCT_ID_PRO", "").strip(),
            "business": os.getenv("DODO_PRODUCT_ID_BUSINESS", "").strip(),
        }
        product_id = ladder_product or product_map.get(plan, "")

        # Agency accounts buy the agency-priced per-brand product when one is
        # configured (e.g. Agency Starter at £69.99 vs Individual £79.99). The
        # account type is re-derived server-side, never taken from the request.
        # Webhooks set Subscription.plan from checkout METADATA (still
        # starter/pro), so swapping the product here changes only the price.
        is_agency_account = False
        try:
            is_agency_account = get_account_type(email) == "agency"
        except Exception:
            logger.exception("account type lookup failed at checkout email=%s", email)
        agency_product_used = False
        if is_agency_account and not ladder_plan:
            agency_product = os.getenv(f"DODO_PRODUCT_ID_AGENCY_{plan.upper()}", "").strip()
            if agency_product:
                product_id = agency_product
                agency_product_used = True

        if not product_id:
            return Response(
                {"error": f"Product not configured for {plan} plan."},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        # NOTE: no Subscription row is created or mutated here. Starting a
        # checkout is not a purchase — the plan is written only once Dodo
        # confirms payment, by _handle_subscription_active (from checkout
        # metadata) or by VerifyCheckoutView reconciling against Dodo's record.
        # Writing it up front let an abandoned checkout silently change the
        # plan an existing subscriber was actually paying for.

        # Auto-apply a discount. Three paths can supply one (first match wins):
        #   1) Active affiliate attribution (creator program) — wins by last-click
        #   2) Pending Referral (user-to-user) — only if no affiliate attribution
        #   3) Agency account type — DODO_AGENCY_DISCOUNT_CODE (15% per-brand promise)
        # Paths 1-2 use the same Dodo discount (DODO_REFEREE_DISCOUNT_CODE).
        # Note: checkout_sessions.create takes the human discount_code (e.g.
        # "VSV4K3RN2DD"), NOT the dsc_... ID. The ID is for subscriptions.update.
        discount_code_to_apply = ""
        discount_source = ""
        referee_code_env = os.getenv("DODO_REFEREE_DISCOUNT_CODE", "").strip()

        try:
            attribution = get_active_attribution(email)
            # If the buyer just clicked an affiliate link but never went
            # through signup, attribution will be empty. Mint one from the
            # `partner_code` carried up from the client.
            if not attribution and partner_code:
                from apps.partners.services import set_attribution

                attribution = set_attribution(email, partner_code, landing_path="checkout")
            if attribution and referee_code_env:
                discount_code_to_apply = referee_code_env
                discount_source = f"affiliate partner={attribution.partner.code}"
        except Exception:
            logger.exception("partners: attribution lookup failed at checkout email=%s", email)

        if not discount_code_to_apply:
            try:
                referral = Referral.objects.filter(
                    referee_email=email,
                    status=Referral.Status.PENDING,
                ).first()
                if referral and referee_code_env:
                    discount_code_to_apply = referee_code_env
                    discount_source = "referral"
            except Exception:
                logger.exception("referrals: lookup failed at checkout for email=%s", email)

        # 3) Agency accounts: the pricing page promises "15% off every brand you
        # onboard". When a dedicated agency-priced product was used above, the
        # discount is already baked into its price — applying a code on top
        # would double-discount. The code path only covers plans that still
        # check out with the standard Individual product.
        if not discount_code_to_apply and is_agency_account and not ladder_plan and not agency_product_used:
            agency_code_env = os.getenv("DODO_AGENCY_DISCOUNT_CODE", "").strip()
            if agency_code_env:
                discount_code_to_apply = agency_code_env
                discount_source = "agency"

        # An agency subscription bills one unit per brand. Every other plan is a
        # single brand, so a ``brands`` value sent with it is ignored.
        brands = clamp_brand_quantity(request.data.get("brands")) if plan == AGENCY_PLAN else 1

        try:
            # Current Dodo Python SDK: checkout_sessions (not subscriptions.create with payment_link).
            checkout_kwargs = {
                "product_cart": [{"product_id": product_id, "quantity": brands}],
                "return_url": f"{FRONTEND_URL}/payments/success",
                "customer": {
                    "email": email,
                    "name": email.split("@")[0].replace(".", " ").title() or "Customer",
                },
                "metadata": {"email": email, "plan": plan, BRANDS_METADATA_KEY: str(brands)},
            }
            # Pre-fill billing country so Dodo doesn't default to United States.
            # Only `country` is required; other address fields stay optional and
            # the customer fills them at checkout. Currency hint is also passed —
            # Dodo honours it only when the product has Adaptive Pricing enabled.
            if len(country_raw) == 2:
                checkout_kwargs["billing_address"] = {"country": country_raw}
            if len(currency_raw) == 3:
                checkout_kwargs["billing_currency"] = currency_raw
            trial_days = trial_days_for(email)
            if trial_days:
                checkout_kwargs["subscription_data"] = {"trial_period_days": trial_days}
                checkout_kwargs["metadata"][TRIAL_METADATA_KEY] = TRIAL_METADATA_VALUE
            if discount_code_to_apply:
                checkout_kwargs["discount_code"] = discount_code_to_apply
                logger.info(
                    "checkout: applying discount_code=%s source=%s email=%s",
                    discount_code_to_apply,
                    discount_source,
                    email,
                )
            checkout_session = dodo.checkout_sessions.create(**checkout_kwargs)

            checkout_url = getattr(checkout_session, "checkout_url", None) or getattr(
                checkout_session, "url", None
            )
            if not checkout_url:
                logger.error("Dodo checkout session missing checkout_url: %s", checkout_session)
                return Response(
                    {"error": "Checkout session created but no redirect URL returned."},
                    status=status.HTTP_502_BAD_GATEWAY,
                )

            return Response({"checkout_url": checkout_url, "trial_days": trial_days, "brands": brands})
        except AuthenticationError:
            mode = dodo_mode_public()
            diag = _dodo_opposite_mode_hint()
            logger.warning(
                "Dodo checkout 401: key/write-access/mode mismatch (dodo_mode=%s)",
                mode,
            )
            return Response(
                {
                    "error": (
                        "Dodo returned 401 (unauthorized). Use a secret API key from the "
                        f"same Dodo dashboard mode as this server ({mode}): "
                        "Developer → API Keys, with write access enabled. "
                        "Set DODO_API_KEY or DODO_PAYMENTS_API_KEY to the raw token only (no 'Bearer '). "
                        "Product ids (DODO_PRODUCT_ID_*) must exist in that same mode. "
                        "Restart Django after editing ranking-be/.env." + diag
                    ),
                    "dodo_mode": mode,
                },
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except PermissionDeniedError as e:
            mode = dodo_mode_public()
            logger.warning("Dodo checkout 403: likely read-only API key (%s)", e)
            return Response(
                {
                    "error": (
                        "Dodo returned 403 (forbidden). The API key may be read-only. "
                        "Create a new key in Developer → API Keys with write access enabled, "
                        "then update DODO_API_KEY in ranking-be/.env and restart Django."
                    ),
                    "dodo_mode": mode,
                },
                status=status.HTTP_502_BAD_GATEWAY,
            )
        except Exception as e:
            logger.exception("Dodo checkout error")
            return Response(
                {
                    "error": str(e),
                    "dodo_mode": dodo_mode_public(),
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


def _lifecycle_status_fields(email, sub=None):
    """Trial and cancellation fields shared by every branch of the status response."""
    trial_ends_at = None
    if sub and sub.status == Subscription.Status.TRIALING and sub.current_period_end:
        trial_ends_at = sub.current_period_end.isoformat()
    from apps.organizations.models import Organization

    from .free_grant import GRANT_DAYS, is_free_grant_eligible

    return {
        # Which result sections this account sees, sees blurred, or cannot open yet.
        "access": result_access.access_map(email),
        # Days of free access the first analysis will unlock, 0 when it will not.
        "free_grant_days": GRANT_DAYS if is_free_grant_eligible(email) else 0,
        "is_free_grant": bool(sub and sub.is_free_grant),
        "trial_days": trial_days_for(email),
        "trial_ends_at": trial_ends_at,
        "cancel_at_period_end": bool(sub and sub.cancel_at_period_end),
        "brand_limit": effective_max_projects(email),
        "brands_used": Organization.objects.filter(owner_email=email).count(),
    }


class SubscriptionStatusView(APIView):
    """GET /api/payments/status/?email="""

    permission_classes = [AllowAny]
    # Polled every 2s by /payments/success and on every dashboard mount —
    # the default 100/hour anon ceiling locks legit users out within seconds.
    throttle_classes = [PollingThrottle]

    def get(self, request):
        starter = PLAN_LIMITS["starter"]
        business = PLAN_LIMITS["business"]

        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err

        account_type = get_account_type(email)

        # @optiminastic.com → free unlimited access (business tier)
        if is_internal_email(email):
            return Response(
                {
                    "is_active": True,
                    "status": "active",
                    "current_period_end": None,
                    "currency": "gbp",
                    "plan": "business",
                    "plan_label": "Max (Internal)",
                    "limits": business,
                    "account_type": account_type,
                    "invoice_available": False,
                    **_lifecycle_status_fields(email),
                }
            )

        try:
            sub = Subscription.objects.get(email=email)
            return Response(
                {
                    "is_active": sub.is_active,
                    "status": sub.status,
                    "current_period_end": sub.current_period_end.isoformat()
                    if sub.current_period_end
                    else None,
                    "currency": sub.currency,
                    "plan": sub.plan,
                    "plan_label": sub.limits["label"],
                    "limits": sub.limits,
                    "account_type": account_type,
                    "invoice_available": bool(sub.last_invoice_payment_id),
                    "customer_since": sub.created_at.isoformat(),
                    **_lifecycle_status_fields(email, sub),
                }
            )
        except Subscription.DoesNotExist:
            return Response(
                {
                    "is_active": False,
                    "status": "none",
                    "current_period_end": None,
                    "currency": "gbp",
                    "plan": "starter",
                    "plan_label": starter["label"],
                    "limits": starter,
                    "account_type": account_type,
                    "invoice_available": False,
                    **_lifecycle_status_fields(email),
                }
            )


class CancelSubscriptionView(APIView):
    """POST /api/payments/cancel/ - stop renewal at the end of the trial or paid period.

    Access continues until ``current_period_end``; Dodo then ends the
    subscription and the ``subscription.cancelled`` webhook records it. During a
    free trial this means the card is never charged. The caller must be a
    verified identity: the body email is never trusted for a destructive action.
    """

    permission_classes = [AllowAny]

    def post(self, request):
        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err

        sub = Subscription.objects.filter(email=email).first()
        if not sub or not sub.payment_subscription_id or not sub.is_active:
            return Response({"error": "No active subscription to cancel."}, status=status.HTTP_404_NOT_FOUND)

        if not sub.cancel_at_period_end:
            dodo = _get_dodo()
            if not dodo:
                return Response(
                    {"error": "Payment system not configured."},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )
            try:
                dodo.subscriptions.update(
                    sub.payment_subscription_id,
                    cancel_at_next_billing_date=True,
                    cancel_reason="cancelled_by_customer",
                )
            except Exception:
                logger.exception("Dodo cancel failed for %s", email)
                return Response(
                    {"error": "Could not cancel right now. Please try again."},
                    status=status.HTTP_502_BAD_GATEWAY,
                )
            sub.cancel_at_period_end = True
            sub.save(update_fields=["cancel_at_period_end"])
            logger.info("Subscription set to cancel at period end for %s", email)

        return Response(
            {
                "cancel_at_period_end": True,
                "access_until": sub.current_period_end.isoformat() if sub.current_period_end else None,
            }
        )


class AccountTypeView(APIView):
    """GET/POST /api/account/type/ — read or set an email's account type.

    Account type (Individual / Brand vs Agency) is the user's own self-service
    choice; it only changes their project cap, which is then enforced
    server-side from the AccountProfile row on every limited write. Enforcement
    NEVER reads the type from a request body — only this setter writes it.
    Matches the repo's existing email-keyed AllowAny account endpoints.
    """

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        from .models import AccountProfile

        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err
        account_type = get_account_type(email)
        row = AccountProfile.objects.filter(email=email).values("agency_name", "role").first() or {}
        return Response(
            {
                "email": email,
                "account_type": account_type,
                "is_agency": account_type == "agency",
                "agency_name": row.get("agency_name") or "",
                "role": row.get("role") or "",
            }
        )

    def post(self, request):
        from .models import AccountProfile

        # Account type raises the brand cap, so it must only ever be settable
        # for the caller's OWN account. Resolve through the identity seam: a
        # JWT-authenticated caller is pinned to their verified address, and
        # flipping REQUIRE_VERIFIED_IDENTITY closes the legacy body-email path
        # here along with everything else.
        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err
        claimed = (request.data.get("email") or "").lower().strip()
        if verified_email(request) and claimed and claimed != email:
            return Response(
                {"error": "Cannot change the account type of another account."},
                status=status.HTTP_403_FORBIDDEN,
            )

        account_type = (request.data.get("account_type") or "").lower().strip()
        if account_type not in AccountProfile.AccountType.values:
            return Response({"error": "Invalid account_type."}, status=status.HTTP_400_BAD_REQUEST)

        # Agency accounts require a work email. Personal/free providers are
        # rejected here as defense-in-depth — the client enforces the same rule
        # on both the typed-email and Google paths, but never trust the client.
        # Internal (@optiminastic) emails are exempt for testing.
        if (
            account_type == AccountProfile.AccountType.AGENCY
            and not is_internal_email(email)
            and is_free_email(email)
        ):
            return Response(
                {"error": "Agency accounts require a work email."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Optional agency name + role, captured on the dedicated agency sign-up
        # step. Trimmed and length-capped; only stored for agency accounts
        # (ignored for individuals, who have no agency name/role).
        agency_name = (request.data.get("agency_name") or "").strip()[:255]
        role = (request.data.get("role") or "").strip()[:100]

        # Set the NOT NULL string fields explicitly on create so a schema/code
        # drift (DB has the column NOT NULL but a deployed build lacks the model
        # default) can't insert null and 500 the onboarding step.
        profile, _ = AccountProfile.objects.get_or_create(
            email=email,
            defaults={"role": "", "agency_name": ""},
        )
        update_fields = []
        if profile.account_type != account_type:
            profile.account_type = account_type
            update_fields.append("account_type")
        if account_type == AccountProfile.AccountType.AGENCY:
            if agency_name and profile.agency_name != agency_name:
                profile.agency_name = agency_name
                update_fields.append("agency_name")
            if role and profile.role != role:
                profile.role = role
                update_fields.append("role")
        if update_fields:
            update_fields.append("updated_at")
            profile.save(update_fields=update_fields)
        return Response(
            {
                "email": email,
                "account_type": profile.account_type,
                "is_agency": profile.account_type == "agency",
                "agency_name": profile.agency_name,
                "role": profile.role,
            }
        )


def _payment_belongs_to(sub: Subscription, payment_id: str) -> bool:
    """Whether a payment is this account's own; a payment id alone never opens an invoice."""
    record = InvoiceRecord.objects.filter(payment_id=payment_id).first()
    if record is not None:
        return record.email.lower() == sub.email.lower()
    if payment_id == sub.last_invoice_payment_id:
        return True
    if not sub.payment_subscription_id:
        return False
    # Payments from before InvoiceRecord existed: ask Dodo for this subscription's own list.
    items, _err = list_payments_for_subscription(sub.payment_subscription_id)
    return any((p.get("payment_id") or p.get("id")) == payment_id for p in items or [])


class DownloadInvoiceView(APIView):
    """GET /api/payments/invoice/?email=&payment_id= — Invoice PDF for a Dodo payment.

    If ``payment_id`` is omitted, falls back to the subscription's last recorded
    payment (set by webhook). Passing ``payment_id`` explicitly lets the
    billing page download any past invoice from the InvoiceListView table.
    """

    permission_classes = [AllowAny]

    def get(self, request):
        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err
        payment_id = (request.query_params.get("payment_id") or "").strip()

        if is_internal_email(email):
            return Response({"error": "No invoice for internal accounts."}, status=status.HTTP_404_NOT_FOUND)

        try:
            sub = Subscription.objects.get(email=email)
        except Subscription.DoesNotExist:
            return Response({"error": "No subscription found."}, status=status.HTTP_404_NOT_FOUND)

        if not payment_id:
            payment_id = sub.last_invoice_payment_id

        if not payment_id:
            return Response(
                {"error": "No invoice yet. It appears after your first successful charge."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if not _payment_belongs_to(sub, payment_id):
            return Response({"error": "No invoice found."}, status=status.HTTP_404_NOT_FOUND)

        pdf, err = resolve_invoice_pdf(payment_id)

        if not pdf:
            logger.warning("Invoice download failed for %s payment_id=%s: %s", email, payment_id, err)
            # 404 from Dodo usually means a payment that never existed —
            # semantically NOT a gateway error, so return 404 to avoid
            # Cloudflare wrapping it in its own 502 page. Other upstream tags
            # (network_error, upstream_5xx, not_configured) are genuine infra
            # failures → 502.
            http_status = status.HTTP_404_NOT_FOUND if err == "upstream_404" else status.HTTP_502_BAD_GATEWAY
            return Response(
                {
                    "error": "Could not retrieve invoice from payment provider.",
                    "upstream": err or "unknown",
                },
                status=http_status,
            )

        safe_name = payment_id.replace("/", "_")[:80]
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'attachment; filename="signalor-invoice-{safe_name}.pdf"'
        return response


def _shape_payment_row(p: dict) -> dict:
    """Reduce a Dodo payment object to the minimal shape the billing table needs.

    Dodo's ``total_amount`` is in minor units (cents/paise/etc.) — divide by 100
    for display. Status comes through as ``status`` or ``payment_status``.
    """
    amount_minor = p.get("total_amount") or p.get("amount") or 0
    try:
        amount = float(amount_minor) / 100.0 if amount_minor else None
    except (TypeError, ValueError):
        amount = None
    return {
        "payment_id": p.get("payment_id") or p.get("id") or "",
        "created_at": p.get("created_at") or p.get("timestamp"),
        "amount": amount,
        "currency": p.get("currency") or p.get("settlement_currency") or "",
        "status": (p.get("status") or p.get("payment_status") or "").lower() or None,
    }


class InvoiceListView(APIView):
    """GET /api/payments/invoices/?email= — full invoice history.

    Strategy: prefer the local InvoiceRecord table (populated by the webhook
    on every successful payment going forward). Fall back to Dodo API for
    legacy users whose payments predate the InvoiceRecord table — those
    will progressively move to local storage as renewals fire.
    """

    permission_classes = [AllowAny]

    def get(self, request):
        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err

        if is_internal_email(email):
            return Response({"items": []})

        # Prefer local table — no upstream call, includes $0 / discounted rows.
        local_rows = InvoiceRecord.objects.filter(email=email).order_by("-created_at")
        if local_rows.exists():
            items = [
                {
                    "payment_id": r.payment_id,
                    "created_at": r.created_at.isoformat(),
                    "amount": float(r.amount) if r.amount is not None else None,
                    "currency": r.currency,
                    "status": r.status,
                    "plan": r.plan,
                }
                for r in local_rows
            ]
            return Response({"items": items})

        try:
            sub = Subscription.objects.get(email=email)
        except Subscription.DoesNotExist:
            return Response({"items": []})

        if not sub.payment_subscription_id:
            # Subscription was never linked to a Dodo subscription id (e.g. legacy
            # rows or one-off charges). Fetch the single known payment by id so
            # the UI gets real date/amount/status instead of empty cells.
            if sub.last_invoice_payment_id:
                payment, err = retrieve_payment(sub.last_invoice_payment_id)
                if payment is None:
                    logger.warning(
                        "Invoice retrieve failed for %s payment=%s: %s",
                        email,
                        sub.last_invoice_payment_id,
                        err,
                    )
                    # Surface the payment_id so the PDF link still works, even
                    # if Dodo couldn't enrich the other fields.
                    return Response(
                        {
                            "items": [
                                {
                                    "payment_id": sub.last_invoice_payment_id,
                                    "created_at": None,
                                    "amount": None,
                                    "currency": None,
                                    "status": None,
                                }
                            ],
                        }
                    )
                return Response({"items": [_shape_payment_row(payment)]})
            return Response({"items": []})

        items, err = list_payments_for_subscription(sub.payment_subscription_id)
        if items is None:
            logger.warning("Invoice list failed for %s: %s", email, err)
            return Response({"items": [], "error": "upstream"}, status=status.HTTP_200_OK)

        out = [_shape_payment_row(p) for p in items]
        # Newest first — Dodo usually orders this way but normalize defensively.
        out.sort(key=lambda r: r.get("created_at") or "", reverse=True)
        return Response({"items": out})


# Freshness window for Dodo webhook signatures. Matches the Standard Webhooks
# recommendation (and the Slack verifier in apps/integrations) — long enough for
# provider retries and clock skew, short enough that a captured request expires.
WEBHOOK_SIGNATURE_MAX_AGE_SEC = 60 * 5


def _webhook_timestamp_fresh(raw: str, *, now: float | None = None) -> bool:
    """Whether a Standard Webhooks timestamp header is inside the tolerance.

    Fails closed: a non-numeric or absent timestamp is not fresh. Future-dated
    stamps are bounded by the same window so a forged-ahead clock cannot mint a
    long-lived request.
    """
    try:
        sent = float(raw)
    except (TypeError, ValueError):
        return False
    current = time.time() if now is None else now
    return abs(current - sent) <= WEBHOOK_SIGNATURE_MAX_AGE_SEC


@method_decorator(csrf_exempt, name="dispatch")
class DodoWebhookView(APIView):
    """POST /api/payments/webhook/ — Dodo Payments webhook handler.

    Uses Standard Webhooks spec for signature verification.
    """

    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        webhook_secret = os.getenv("DODO_WEBHOOK_SECRET", "")
        if not webhook_secret:
            logger.warning("DODO_WEBHOOK_SECRET not configured")
            return HttpResponse(status=400)

        # Verify webhook signature (Standard Webhooks spec)
        payload = request.body
        signature = request.META.get("HTTP_WEBHOOK_SIGNATURE", "")
        timestamp = request.META.get("HTTP_WEBHOOK_TIMESTAMP", "")
        msg_id = request.META.get("HTTP_WEBHOOK_ID", "")

        if not signature or not timestamp:
            logger.warning("Missing webhook signature headers")
            return HttpResponse(status=400)

        # Replay protection (Standard Webhooks §"Timestamp"). The timestamp is
        # inside the signed payload, so it cannot be edited without breaking the
        # signature — but without a freshness window a captured request stays
        # valid forever, and re-posting one `subscription.active` would keep
        # reactivating a cancelled subscription. Dodo retries within minutes, so
        # the tolerance is wide enough to survive ordinary clock skew.
        if not _webhook_timestamp_fresh(timestamp):
            logger.warning("Dodo webhook timestamp outside tolerance")
            return HttpResponse(status=400)

        # Standard Webhooks verification: HMAC-SHA256 of "{msg_id}.{timestamp}.{body}".
        # Per the spec, the secret arrives as "whsec_<base64>"; strip the prefix
        # before decoding — leaving it in makes base64 fail with a "1 more than
        # a multiple of 4" length error because `_` isn't in the standard
        # base64 alphabet.
        try:
            import base64

            secret_material = webhook_secret
            if secret_material.startswith("whsec_"):
                secret_material = secret_material[len("whsec_") :]
            secret_bytes = base64.b64decode(secret_material)
            to_sign = f"{msg_id}.{timestamp}.{payload.decode('utf-8')}"
            expected = base64.b64encode(
                hmac.new(secret_bytes, to_sign.encode("utf-8"), hashlib.sha256).digest()
            ).decode("utf-8")

            # Signature header can have multiple sigs: "v1,<sig1> v1,<sig2>"
            sigs = [s.split(",", 1)[-1] for s in signature.split(" ") if "," in s]
            if not any(hmac.compare_digest(expected, s) for s in sigs):
                logger.warning("Dodo webhook signature mismatch")
                return HttpResponse(status=400)
        except Exception as e:
            logger.warning("Dodo webhook verification error: %s", e)
            return HttpResponse(status=400)

        try:
            event = json.loads(payload)
        except json.JSONDecodeError:
            return HttpResponse(status=400)

        event_type = event.get("type", "")
        data = event.get("data", {})

        logger.info("Dodo webhook: %s", event_type)

        if event_type == "subscription.active":
            self._handle_subscription_active(data)
        elif event_type == "subscription.renewed":
            self._handle_subscription_renewed(data)
        elif event_type == "subscription.on_hold":
            self._handle_subscription_on_hold(data)
        elif event_type == "subscription.failed":
            self._handle_subscription_failed(data)
        elif event_type == "subscription.cancelled":
            self._handle_subscription_cancelled(data)
        elif event_type == "payment.succeeded":
            self._handle_payment_succeeded(data)
        elif event_type in ("payment.refunded", "refund.succeeded", "refund.created"):
            # Dodo's exact refund event name has varied across SDK versions;
            # cover the three observed forms. Body is best-effort.
            self._handle_payment_refunded(data)

        return HttpResponse(status=200)

    def _handle_subscription_active(self, data):
        """Subscription activated (first payment successful)."""
        email = self._extract_email(data)
        if not email:
            return

        sub, _ = Subscription.objects.get_or_create(email=email)
        if is_trial_start(data.get("metadata", {}), sub):
            self._handle_trial_started(data, sub)
            return
        previous_subscription_id = sub.payment_subscription_id
        sub.payment_subscription_id = data.get("subscription_id", sub.payment_subscription_id)
        sub.payment_customer_id = data.get("customer", {}).get("customer_id", sub.payment_customer_id)
        sub.status = "active"
        sub.cancel_at_period_end = False

        # Set plan from metadata if present
        metadata = data.get("metadata", {})
        if isinstance(metadata, dict) and metadata.get("plan") in KNOWN_PLANS:
            sub.plan = metadata["plan"]
        self._set_brand_quota(sub, data, previous_subscription_id)

        next_billing = data.get("next_billing_date")
        if next_billing:
            from dateutil.parser import parse as parse_date

            try:
                sub.current_period_end = parse_date(next_billing)
            except (ValueError, TypeError):
                pass

        sub.save(
            update_fields=[
                "payment_subscription_id",
                "payment_customer_id",
                "status",
                "cancel_at_period_end",
                "current_period_end",
                "plan",
                "brand_quota",
            ]
        )
        self._store_latest_payment_id(data, sub)
        self._save_invoice_record(data, sub)
        self._grant_plan_credits(data, sub)
        logger.info("Subscription activated for %s (plan=%s)", email, sub.plan)

        # Post-payment email sequence (payment-success → invoice → welcome).
        # Runs in a background thread; idempotent on last_invoice_payment_id.
        if not is_internal_email(email):
            sub.refresh_from_db(
                fields=["last_invoice_payment_id", "last_billing_emails_payment_id", "welcome_email_sent_at"]
            )
            self._queue_billing_emails(sub, is_renewal=False)

        # Referral hook (referee side): if THIS email was referred, mark the
        # Referral as PAID and queue a 20%-off reward for the referrer. The
        # actual refund happens later, on the referrer's renewal webhook.
        try:
            from apps.referrals.services import on_referee_first_payment

            on_referee_first_payment(email)
        except Exception:
            logger.exception("referrals: on_referee_first_payment failed for %s", email)

        # Partner-program hook: if this email is attributed to an affiliate,
        # create a PENDING commission row. Idempotent on payment_id.
        try:
            self._record_partner_commission(email, data)
        except Exception:
            logger.exception("partners: record_commission failed for %s", email)

    def _set_brand_quota(self, sub, data, previous_subscription_id):
        """Record how many brands the customer paid for.

        Only the agency plan bills per brand, so every other plan is one brand.
        A replayed activation for the SAME subscription never lowers the quota:
        a payload is a snapshot from when it was sent, and a later quantity
        increase must not be undone by an old event arriving again.
        """
        if sub.plan != AGENCY_PLAN:
            sub.brand_quota = DEFAULT_BRAND_QUOTA
            return
        bought = brands_from_payload(data)
        same_subscription = bool(previous_subscription_id) and (
            previous_subscription_id == sub.payment_subscription_id
        )
        sub.brand_quota = max(bought, sub.brand_quota) if same_subscription else bought

    def _complete_trial(self, sub, data, *, charged):
        """Turn a trial into an active subscription once money has moved.

        Called from every event that can carry the first real charge, so the order
        Dodo delivers them in does not matter. Returns True only on the transition,
        which is the one moment the first-payment side effects run.
        """
        if not charged or sub.status != Subscription.Status.TRIALING:
            return False
        sub.status = Subscription.Status.ACTIVE
        sub.save(update_fields=["status"])
        try:
            from apps.referrals.services import on_referee_first_payment

            on_referee_first_payment(sub.email)
        except Exception:
            logger.exception("referrals: on_referee_first_payment failed for %s", sub.email)
        try:
            self._record_partner_commission(sub.email, data)
        except Exception:
            logger.exception("partners: record_commission failed for %s", sub.email)
        logger.info("Trial converted to a paid subscription for %s", sub.email)
        return True

    def _handle_trial_started(self, data, sub):
        """A trial checkout completed: access starts now, billing starts on day 8.

        Nothing has been charged, so none of the paid-purchase side effects run
        here. They run once from ``_complete_trial`` when the first real charge lands.
        """
        previous_subscription_id = sub.payment_subscription_id
        sub.payment_subscription_id = data.get("subscription_id", sub.payment_subscription_id)
        sub.payment_customer_id = data.get("customer", {}).get("customer_id", sub.payment_customer_id)
        sub.status = Subscription.Status.TRIALING
        sub.cancel_at_period_end = False
        metadata = data.get("metadata", {})
        if metadata.get("plan") in KNOWN_PLANS:
            sub.plan = metadata["plan"]
        self._set_brand_quota(sub, data, previous_subscription_id)
        trial_ends = period_end(data)
        if trial_ends:
            sub.current_period_end = trial_ends
        sub.save(
            update_fields=[
                "payment_subscription_id",
                "payment_customer_id",
                "status",
                "cancel_at_period_end",
                "current_period_end",
                "plan",
                "brand_quota",
            ]
        )
        logger.info("Trial started for %s (plan=%s)", sub.email, sub.plan)

    def _handle_subscription_renewed(self, data):
        """Subscription renewed for next period."""
        sub = self._find_subscription(data)
        if not sub:
            return

        first_charge = self._complete_trial(sub, data, charged=True)
        sub.status = "active"
        next_billing = data.get("next_billing_date")
        if next_billing:
            from dateutil.parser import parse as parse_date

            try:
                sub.current_period_end = parse_date(next_billing)
            except (ValueError, TypeError):
                pass

        sub.save(update_fields=["status", "current_period_end"])
        self._store_latest_payment_id(data, sub)
        self._save_invoice_record(data, sub)
        self._grant_plan_credits(data, sub)
        logger.info("Subscription renewed for %s", sub.email)

        # Renewal: fire the same 3-email sequence with is_renewal=True so
        # the welcome template renders the "thanks for staying" variant.
        if not is_internal_email(sub.email):
            sub.refresh_from_db(
                fields=["last_invoice_payment_id", "last_billing_emails_payment_id", "welcome_email_sent_at"]
            )
            self._queue_billing_emails(sub, is_renewal=not first_charge)

        # Referral hook: a renewal landed — if this email is a referrer with
        # any queued PENDING ReferralReward, issue a 20% partial refund on the
        # just-charged renewal payment.
        try:
            from apps.referrals.services import on_referrer_renewal

            on_referrer_renewal(sub.email, webhook_data=data)
        except Exception:
            logger.exception("referrals: on_referrer_renewal failed for %s", sub.email)

    def _handle_subscription_on_hold(self, data):
        """Renewal payment failed — subscription on hold."""
        sub = self._find_subscription(data)
        if not sub:
            return

        sub.status = "past_due"
        sub.save(update_fields=["status"])
        logger.info("Subscription on hold for %s", sub.email)

    def _handle_subscription_failed(self, data):
        """Subscription creation failed."""
        sub = self._find_subscription(data)
        if not sub:
            return

        sub.status = "unpaid"
        sub.save(update_fields=["status"])
        logger.info("Subscription failed for %s", sub.email)

    def _handle_subscription_cancelled(self, data):
        """Subscription cancelled."""
        sub = self._find_subscription(data)
        if not sub:
            return

        sub.status = "canceled"
        sub.save(update_fields=["status"])
        logger.info("Subscription cancelled for %s", sub.email)

        # Referral hook: revoke the referrer's pending reward if their referee
        # cancelled before the renewal fired (no churn protection).
        try:
            from apps.referrals.services import on_referee_cancelled

            on_referee_cancelled(sub.email)
        except Exception:
            logger.exception("referrals: on_referee_cancelled failed for %s", sub.email)

    def _handle_payment_refunded(self, data):
        """Payment refunded — cancel any partner commission tied to that payment.

        Dodo refund payloads can carry either ``original_payment_id`` (newer
        SDKs) or just ``payment_id``. Try both so we cancel the right row even
        if Dodo's field naming drifts. PAID commissions are never reversed —
        once the creator has been wired the money we eat that refund.
        """
        # Prefer original_payment_id when present (refund payloads). Fall back
        # to the recursive helper, which finds any nested payment_id.
        original_payment_id = ""
        if isinstance(data, dict):
            for key in ("original_payment_id", "originalPaymentId"):
                v = data.get(key)
                if isinstance(v, str) and v.strip():
                    original_payment_id = v.strip()
                    break
            if not original_payment_id:
                obj = data.get("object")
                if isinstance(obj, dict):
                    for key in ("original_payment_id", "originalPaymentId"):
                        v = obj.get(key)
                        if isinstance(v, str) and v.strip():
                            original_payment_id = v.strip()
                            break
        payment_id = original_payment_id or extract_payment_id_from_webhook(data)
        if not payment_id:
            logger.info("Dodo refund webhook: no payment_id resolvable; skipping")
            return
        try:
            from apps.partners.services import cancel_commission_for_refund

            cancel_commission_for_refund(payment_id)
        except Exception:
            logger.exception("partners: cancel_commission_for_refund failed payment=%s", payment_id)

    def _handle_payment_succeeded(self, data):
        """One-time payment succeeded — activate if linked to subscription."""
        email = self._extract_email(data)
        if not email:
            return

        amount = payment_amount(data)
        if amount == 0:
            # A zero-amount payment is a trial start: nothing was charged.
            return

        sub = None
        try:
            sub = Subscription.objects.get(email=email)
        except Subscription.DoesNotExist:
            pass

        if sub and sub.status == Subscription.Status.TRIALING and not amount:
            # No proof that money moved. Recording this payment would mark the
            # trial as already charged, so wait for the confirmed charge.
            return

        if sub:
            self._store_latest_payment_id(data, sub)
            self._save_invoice_record(data, sub)

        if sub and sub.status == Subscription.Status.TRIALING:
            self._complete_trial(sub, data, charged=True)
            return

        if sub and sub.status != "active":
            sub.status = "active"
            sub.save(update_fields=["status"])
            logger.info("Payment succeeded, subscription activated for %s", email)

    def _extract_email(self, data):
        """Extract email from webhook data."""
        # Try customer object first
        customer = data.get("customer", {})
        if isinstance(customer, dict):
            email = customer.get("email", "")
            if email:
                return email.lower().strip()

        # Try metadata
        metadata = data.get("metadata", {})
        if isinstance(metadata, dict):
            email = metadata.get("email", "")
            if email:
                return email.lower().strip()

        return ""

    def _find_subscription(self, data):
        """Find subscription by ID or email."""
        sub_id = data.get("subscription_id", "")
        if sub_id:
            try:
                return Subscription.objects.get(payment_subscription_id=sub_id)
            except Subscription.DoesNotExist:
                pass

        email = self._extract_email(data)
        if email:
            try:
                return Subscription.objects.get(email=email)
            except Subscription.DoesNotExist:
                pass

        return None

    def _grant_plan_credits(self, data, sub):
        """Plan credits for this payment. Idempotent on the payment id; never breaks the webhook."""
        try:
            from .credits import grant_plan_credits

            grant_plan_credits(sub.email, sub.plan, extract_payment_id_from_webhook(data) or "")
        except Exception:
            logger.exception("credits: plan grant failed for %s", sub.email)

    def _store_latest_payment_id(self, data, sub):
        """Remember latest Dodo payment id for invoice PDF download."""
        if not sub:
            return
        pid = extract_payment_id_from_webhook(data)
        if not pid:
            return
        if sub.last_invoice_payment_id == pid:
            return
        sub.last_invoice_payment_id = pid
        sub.save(update_fields=["last_invoice_payment_id"])
        # Pre-warm B2 cache so the first billing-page click serves from
        # storage instead of waiting on (or failing against) Dodo. Runs in
        # a daemon thread so the webhook returns 200 immediately — Dodo
        # retries the whole event on a slow ack and we don't want that.
        self._prewarm_invoice_cache(pid)

    def _queue_billing_emails(self, sub, is_renewal: bool) -> None:
        """Fire the 3-email post-payment sequence (success → invoice → welcome)
        in a background thread. Idempotent on payment_id: re-delivery of the
        same Dodo webhook won't double-email the customer.
        """
        if not sub or not sub.last_invoice_payment_id:
            return
        pid = sub.last_invoice_payment_id
        if sub.last_billing_emails_payment_id == pid:
            return
        sub.last_billing_emails_payment_id = pid
        update_fields = ["last_billing_emails_payment_id"]
        if not is_renewal and not sub.welcome_email_sent_at:
            sub.welcome_email_sent_at = timezone.now()
            update_fields.append("welcome_email_sent_at")
        sub.save(update_fields=update_fields)
        send_billing_emails(
            email=sub.email,
            plan=sub.plan,
            payment_id=pid,
            is_renewal=is_renewal,
        )

    def _prewarm_invoice_cache(self, payment_id: str) -> None:
        """Fire-and-forget: fetch the invoice PDF and push it into B2."""
        from .invoice_storage import is_b2_enabled

        if not is_b2_enabled() or not payment_id:
            return
        import threading

        def _run():
            try:
                # fetch_payment_invoice_pdf caches to B2 on success.
                from .dodo_invoice import fetch_payment_invoice_pdf

                pdf, err = fetch_payment_invoice_pdf(payment_id)
                if not pdf:
                    logger.info("Invoice pre-warm failed for %s: %s", payment_id, err)
            except Exception:
                logger.exception("Invoice pre-warm crashed for %s", payment_id)

        threading.Thread(target=_run, daemon=True, name=f"invoice-prewarm-{payment_id[:12]}").start()

    def _save_invoice_record(self, data, sub):
        """Persist one InvoiceRecord row per successful payment for history.

        Idempotent on payment_id via unique constraint + get_or_create —
        retried webhooks won't create duplicates.
        """
        from decimal import Decimal

        if not sub:
            return
        pid = extract_payment_id_from_webhook(data)
        if not pid:
            return
        amount_raw = data.get("total_amount") or data.get("amount")
        try:
            amount = Decimal(str(amount_raw)) / 100 if amount_raw is not None else None
        except Exception:
            amount = None
        currency = (data.get("currency") or sub.currency or "usd").lower()
        InvoiceRecord.objects.get_or_create(
            payment_id=pid,
            defaults={
                "email": sub.email,
                "amount": amount,
                "currency": currency,
                "status": "succeeded",
                "plan": sub.plan,
            },
        )

    def _record_partner_commission(self, email, data):
        """Look up affiliate attribution and stage a PENDING commission row.

        Best-effort on amount extraction — Dodo's subscription.active payload
        carries ``recurring_pre_tax_amount``. We use it as both gross and
        post-discount; if a discount was applied the discrepancy is small and
        the admin can adjust the row manually before payout.
        """
        from decimal import Decimal

        from apps.partners.services import record_commission

        payment_id = extract_payment_id_from_webhook(data) or data.get("subscription_id", "")
        if not payment_id:
            logger.info("partners: no payment_id in webhook — skipping commission")
            return

        amount_raw = (
            data.get("recurring_pre_tax_amount") or data.get("amount") or data.get("total_amount") or 0
        )
        try:
            amount = (
                Decimal(str(amount_raw)) / Decimal(100)
                if isinstance(amount_raw, int)
                else Decimal(str(amount_raw))
            )
        except Exception:
            amount = Decimal("0")

        currency = (data.get("currency") or "USD").upper()
        record_commission(
            referee_email=email,
            payment_id=payment_id,
            gross_amount=amount,
            post_discount_amount=amount,
            currency=currency,
        )


class VerifyCheckoutView(APIView):
    """POST /api/payments/verify-checkout/ — webhook-independent activation.

    Activation used to depend entirely on the ``subscription.active`` webhook.
    When that webhook is delayed, misconfigured, or unreachable (always the
    case in local dev), /payments/success spun on "Confirming your payment"
    forever and the just-paid customer stayed paywalled. This endpoint closes
    that gap: given the ``subscription_id`` Dodo appends to the return URL, it
    asks Dodo's API directly and, if Dodo says the subscription is active,
    runs the SAME activation path the webhook would have (plan from metadata,
    idempotent billing emails, referral/partner hooks).

    Trust model: the caller supplies ids, but every fact comes from Dodo's
    record — the activated email is the one Dodo has on the subscription, so
    posting someone else's subscription_id cannot activate the caller's
    account, and replaying it is a no-op (already active).
    """

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def post(self, request):
        email = (request.data.get("email") or "").lower().strip()
        subscription_id = (request.data.get("subscription_id") or "").strip()
        if not email:
            return Response({"error": "Email required."}, status=status.HTTP_400_BAD_REQUEST)

        sub = Subscription.objects.filter(email=email).first()
        if sub and sub.is_active:
            return Response(_active_response(sub, subscription_id))

        if not subscription_id:
            # Nothing to reconcile against — report current state; the client
            # keeps polling for the webhook.
            return Response({"is_active": False, "status": sub.status if sub else "none"})

        dodo = _get_dodo()
        if not dodo:
            return Response({"is_active": False, "status": "unconfigured"})

        try:
            remote = dodo.subscriptions.retrieve(subscription_id)
        except Exception:
            logger.exception("verify-checkout: Dodo retrieve failed id=%s", subscription_id)
            return Response({"is_active": False, "status": sub.status if sub else "none"})

        remote_status = str(getattr(remote, "status", "") or "").lower()
        if remote_status not in ("active", "trialing"):
            return Response({"is_active": False, "status": remote_status or "pending"})

        customer = getattr(remote, "customer", None)
        payer_email = str(getattr(customer, "email", "") or "").lower().strip()
        metadata = dict(getattr(remote, "metadata", None) or {})
        if not payer_email:
            payer_email = str(metadata.get("email", "") or "").lower().strip()
        if payer_email != email:
            # Someone else's subscription id — never activate the caller from it.
            logger.warning("verify-checkout: payer mismatch (request=%s, dodo=%s)", email, payer_email)
            return Response({"is_active": False, "status": sub.status if sub else "none"})

        # Webhook-shaped payload built from Dodo's own record, fed through the
        # exact activation path the webhook uses (idempotent on payment ids).
        data = {
            "subscription_id": str(getattr(remote, "subscription_id", "") or subscription_id),
            "customer": {
                "customer_id": str(getattr(customer, "customer_id", "") or ""),
                "email": payer_email,
            },
            "metadata": metadata,
            "quantity": getattr(remote, "quantity", None),
            "next_billing_date": str(getattr(remote, "next_billing_date", "") or ""),
        }
        try:
            DodoWebhookView()._handle_subscription_active(data)
            logger.info("verify-checkout: reconciled activation for %s (no webhook)", email)
        except Exception:
            logger.exception("verify-checkout: activation failed for %s", email)
            return Response({"is_active": False, "status": sub.status if sub else "none"})

        sub = Subscription.objects.filter(email=email).first()
        if sub and sub.is_active:
            return Response(_active_response(sub, subscription_id, remote))
        return Response({"is_active": False, "status": sub.status if sub else "none"})


# A payment recorded this recently is the one the customer just made at checkout.
_PURCHASE_RECENT = timedelta(days=1)


def _paid_amount(email: str, remote=None) -> tuple[float | None, str | None]:
    """What the checkout just charged, as (amount, ISO currency), or (None, None).

    Prefers the payment the webhook recorded (the real total, with quantity,
    tax and discounts); falls back to Dodo's recurring amount (minor units)
    when verify-checkout activated the subscription before the webhook landed.
    """
    since = timezone.now() - _PURCHASE_RECENT
    record = (
        InvoiceRecord.objects.filter(email=email, created_at__gte=since, amount__isnull=False)
        .order_by("-created_at")
        .first()
    )
    if record and record.amount > 0:
        return float(record.amount), record.currency.upper()
    if remote is None:
        return None, None
    minor = getattr(remote, "recurring_pre_tax_amount", None)
    currency = str(getattr(remote, "currency", "") or "").upper()
    if isinstance(minor, int) and minor > 0 and currency:
        return minor / 100.0, currency
    return None, None


def _active_response(sub: Subscription, subscription_id: str, remote=None) -> dict:
    """Body for an active subscription, plus what the Ads "Purchase" conversion needs.

    ``purchase`` is only returned to a caller who already holds this
    subscription's id (Dodo puts it in the return URL), so this AllowAny
    endpoint never reveals someone's plan or payment from an email alone.
    A trial has not paid anything yet, so it is marked and carries no amount.
    """
    body = {"is_active": True, "status": sub.status}
    if not subscription_id or subscription_id != sub.payment_subscription_id:
        return body
    trial = sub.status == Subscription.Status.TRIALING
    value, currency = (None, None) if trial else _paid_amount(sub.email, remote)
    body["purchase"] = {
        "transaction_id": subscription_id,
        "plan": sub.plan,
        "trial": trial,
        "value": value,
        "currency": currency,
    }
    return body


class UsageView(APIView):
    """GET /api/payments/usage/?email= — current usage vs plan limits."""

    permission_classes = [AllowAny]
    # Read endpoint used by onboarding, billing, and gate cards — must not
    # share the strict anon ceiling.
    throttle_classes = [PollingThrottle]

    def get(self, request):
        from apps.analyzer.models import AnalysisRun
        from apps.organizations.models import Organization

        from .subscription_utils import (
            _tracked_prompt_count,
            effective_max_projects,
            get_account_type,
            get_plan_limits,
            is_internal_email,
        )

        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err

        limits = get_plan_limits(email)
        is_internal = is_internal_email(email)
        # Agency accounts get a raised project cap; this drives BOTH the BE
        # enforcement (project_limit_reached) and the FE onboarding gate
        # (use-project-usage reads at_limit.projects).
        max_projects = effective_max_projects(email)

        # Projects (orgs) owned by this email
        projects_used = Organization.objects.filter(owner_email=email).count()

        # Prompts that consume quota — same scoping as enforcement (non-deleted,
        # current billing period) so the bar matches what actually gates the user.
        prompts_used = _tracked_prompt_count(email)

        # Analysis runs this month
        from django.utils import timezone as tz

        now = tz.now()
        runs_this_month = AnalysisRun.objects.filter(
            email=email,
            created_at__year=now.year,
            created_at__month=now.month,
        ).count()

        # Count quotas use trailing windows (see subscription_utils
        # QUOTA_WINDOW_DAYS), not calendar months — the numbers here must match
        # what the enforcement helpers actually count or the bars will drift
        # from the 403s. Usage is aggregated across the account's brands;
        # the caps themselves apply PER BRAND.
        from datetime import timedelta

        from .subscription_utils import QUOTA_WINDOW_DAYS, autofix_generations

        window_start = now - timedelta(days=QUOTA_WINDOW_DAYS)
        analyses_30d = AnalysisRun.objects.filter(email__iexact=email, created_at__gte=window_start).count()

        # Same row filter as enforcement, aggregated across all owned brands.
        org_ids = list(Organization.objects.filter(owner_email=email).values_list("id", flat=True))
        if org_ids:
            autofixes_30d = (
                autofix_generations(window_start).filter(analysis_run__organization_id__in=org_ids).count()
            )
            autofixes_today = (
                autofix_generations(now - timedelta(days=1))
                .filter(analysis_run__organization_id__in=org_ids)
                .count()
            )
        else:
            autofixes_30d = 0
            autofixes_today = 0

        # AI allowance: expose the fraction used, never raw USD — the budget is
        # a cost-control internal, not a priced feature.
        ai_allowance = {"uncapped": True, "used_pct": 0}
        try:
            from apps.analyzer.services.llm_spend import check_budget

            budget = check_budget(email)
            if not budget.uncapped:
                ai_allowance = {
                    "uncapped": False,
                    "used_pct": min(100, round(100 * budget.spent_usd / budget.limit_usd)),
                }
        except Exception:
            logger.exception("Usage: AI allowance lookup failed for %s", email)

        # Engines allowed on current plan
        allowed_engines = limits.get("engines", [])

        def _cap(key: str) -> int:
            """Plan cap for display. 0 = uncapped; internal accounts read as 0."""
            return 0 if is_internal else int(limits.get(key, 0) or 0)

        # Brand/prompt caps follow the same "0 = unlimited" contract as the
        # count quotas above. Without this the UI rendered the internal sentinel
        # verbatim — "1 / 1000 projects, 0%" — which reads as a real allowance
        # nobody sells. AGENCY_MAX_PROJECTS is the uncapped marker, not a limit.
        projects_cap = 0 if (is_internal or max_projects >= AGENCY_MAX_PROJECTS) else max_projects
        prompts_cap = _cap("max_prompts")

        return Response(
            {
                "plan": "business"
                if is_internal
                else (_get_sub_plan(email) if not is_internal else "business"),
                "account_type": get_account_type(email),
                "window_days": QUOTA_WINDOW_DAYS,
                "limits": {
                    # 0 = unlimited (see projects_cap / prompts_cap above).
                    "max_projects": projects_cap,
                    "max_prompts": prompts_cap,
                    "engines": allowed_engines,
                    # Per-brand count quotas (0 = unlimited).
                    "max_analyses_per_month": _cap("max_analyses_per_month"),
                    "max_autofixes_per_month": _cap("max_autofixes_per_month"),
                    "max_autofixes_per_day": _cap("max_autofixes_per_day"),
                    "max_autofix_regens": _cap("max_autofix_regens"),
                    # Backlink credits the plan adds with every payment; 0 = none.
                    "monthly_credits": int(settings.PLAN_MONTHLY_CREDITS.get(_get_sub_plan(email), 0) or 0),
                },
                "usage": {
                    "projects": projects_used,
                    "prompts": prompts_used,
                    "runs_this_month": runs_this_month,
                    "analyses_30d": analyses_30d,
                    "autofixes_30d": autofixes_30d,
                    "autofixes_today": autofixes_today,
                },
                "ai_allowance": ai_allowance,
                "at_limit": {
                    # An unlimited cap is 0, so guard before comparing — a bare
                    # ">= 0" would report every uncapped account as at its limit.
                    "projects": bool(projects_cap) and projects_used >= projects_cap,
                    "prompts": bool(prompts_cap) and prompts_used >= prompts_cap,
                },
            }
        )


def _get_sub_plan(email: str) -> str:
    """Return plan key for an email, defaulting to starter."""
    try:
        sub = Subscription.objects.get(email=email)
        return sub.plan if sub.is_active else "starter"
    except Subscription.DoesNotExist:
        return "starter"


class PlanListView(APIView):
    """GET /api/plans/ — list all available plans."""

    permission_classes = [AllowAny]

    def get(self, request):
        plans = []
        for key, cfg in PLAN_LIMITS.items():
            plans.append(
                {
                    "id": key,
                    "label": cfg["label"],
                    "price_gbp": cfg["price_gbp"],
                    "max_projects": cfg["max_projects"],
                    "max_prompts": cfg["max_prompts"],
                    "engines": cfg["engines"],
                }
            )
        return Response(plans)


class PlanPricesView(APIView):
    """GET /api/payments/plan-prices/ — live prices fetched from Dodo.

    Replaces the frontend's EUR-rate math. Returns whatever the Dodo SDK
    reports for each product so the pricing page always matches the real
    checkout amount. Cached briefly to avoid hammering Dodo on every load.

    Response shape:
      {
        "starter": { "currency": "USD", "amount_minor": 1999, "amount": 19.99,
                     "interval": "Month", "interval_count": 1 },
        "pro":     { ... },
        "business":{ ... },
        "source":  "dodo"  | "fallback"
      }

    Each plan entry can be null if its product is not configured.
    """

    permission_classes = [AllowAny]
    # Loaded by the landing pricing teaser + /pricing — gets hit on every
    # public visit. Cache absorbs cost; throttle protects against the rare
    # loop without locking out legitimate viewers.
    throttle_classes = [PollingThrottle]
    _CACHE_KEY = "dodo_plan_prices_v1"
    _CACHE_TTL = 600  # 10 minutes

    def get(self, request):
        from django.core.cache import cache

        cached = cache.get(self._CACHE_KEY)
        if cached is not None:
            return Response(cached)

        product_map = {
            "starter": os.getenv("DODO_PRODUCT_ID_STARTER", os.getenv("DODO_PRODUCT_ID", "")).strip(),
            "agency": os.getenv("DODO_PRODUCT_ID_AGENCY", "").strip(),
            "pro": os.getenv("DODO_PRODUCT_ID_PRO", "").strip(),
            "business": os.getenv("DODO_PRODUCT_ID_BUSINESS", "").strip(),
        }

        dodo = _get_dodo()
        if not dodo:
            return Response(
                {k: None for k in product_map} | {"source": "fallback"},
                status=status.HTTP_200_OK,
            )

        result: dict = {"source": "dodo"}
        # FX rates loaded lazily from the first product's base currency.
        fx_rates: dict[str, float] | None = None
        for plan_key, product_id in product_map.items():
            if not product_id:
                result[plan_key] = None
                continue
            try:
                product = dodo.products.retrieve(product_id)
                if fx_rates is None:
                    base_ccy = getattr(getattr(product, "price", None), "currency", None) or "USD"
                    fx_rates = _fetch_fx_rates(base_ccy)
                result[plan_key] = _serialize_dodo_price(product, fx_rates)
            except Exception as e:
                logger.warning("plan-prices: dodo retrieve failed for %s (%s): %s", plan_key, product_id, e)
                result[plan_key] = None

        cache.set(self._CACHE_KEY, result, self._CACHE_TTL)
        return Response(result)


def _serialize_dodo_price(product, fx_rates: dict[str, float] | None = None) -> dict | None:
    """Pull the current recurring price out of a Dodo Product object.

    Dodo's SDK returns the product with a ``price`` object whose shape varies
    between recurring_price (subscriptions) and one_time_price. We surface
    what the pricing page needs: the base currency + amount, plus a
    ``prices_by_currency`` map computed via FX rates so non-base-currency
    visitors see an approximate localized total. Dodo applies the real FX
    at checkout — these page-side numbers are within ~1% of that.
    """
    price = getattr(product, "price", None)
    if price is None and isinstance(product, dict):
        price = product.get("price")
    if price is None:
        return None

    def _g(obj, key, default=None):
        if isinstance(obj, dict):
            return obj.get(key, default)
        return getattr(obj, key, default)

    currency = (_g(price, "currency") or "USD").upper()
    amount_minor = _g(price, "price")
    if amount_minor is None:
        amount_minor = _g(price, "amount")
    try:
        amount_minor = int(amount_minor) if amount_minor is not None else None
    except (TypeError, ValueError):
        amount_minor = None
    if amount_minor is None:
        return None

    interval = _g(price, "payment_frequency_interval") or "Month"
    interval_count = _g(price, "payment_frequency_count") or 1

    base_amount = amount_minor / 100
    prices_by_currency: dict[str, float] = {currency: round(base_amount, 2)}
    if fx_rates:
        for code, rate in fx_rates.items():
            if code == currency or not isinstance(rate, (int, float)) or rate <= 0:
                continue
            prices_by_currency[code] = round(base_amount * rate, 2)

    return {
        "currency": currency,
        "amount_minor": amount_minor,
        "amount": round(base_amount, 2),
        "interval": interval,
        "interval_count": interval_count,
        "prices_by_currency": prices_by_currency,
    }


def _fetch_fx_rates(base_currency: str) -> dict[str, float]:
    """Pull spot FX rates with the given base. Cached for 24h. Empty on failure
    — callers degrade gracefully (single-currency display)."""
    import requests
    from django.core.cache import cache

    base_currency = base_currency.upper()
    cache_key = f"fx_rates_v1_{base_currency}"
    cached = cache.get(cache_key)
    if cached is not None:
        return cached

    rates: dict[str, float] = {}
    try:
        resp = requests.get(
            f"https://open.er-api.com/v6/latest/{base_currency}",
            timeout=4,
        )
        data = resp.json() if resp.ok else {}
        if data.get("result") == "success":
            raw = data.get("rates") or {}
            # Keep only the currencies we display on the page.
            for code in ("USD", "EUR", "INR", "GBP", "AUD", "CAD", "SGD", "AED", "JPY"):
                if code in raw:
                    rates[code] = float(raw[code])
    except Exception as e:
        logger.warning("plan-prices: FX fetch failed (%s): %s", base_currency, e)

    cache.set(cache_key, rates, 24 * 3600)
    return rates


class TerminateAccountView(APIView):
    """POST /api/account/terminate/ — soft delete, deactivates in 24h."""

    permission_classes = [AllowAny]

    def post(self, request):
        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err

        sub, _ = Subscription.objects.get_or_create(email=email)

        if sub.deactivated_at:
            return Response(
                {
                    "message": "Account already scheduled for deactivation.",
                    "deactivated_at": sub.deactivated_at.isoformat(),
                }
            )

        sub.deactivated_at = timezone.now() + timedelta(hours=24)
        sub.save(update_fields=["deactivated_at"])
        logger.info("Account termination scheduled for %s at %s", email, sub.deactivated_at)

        return Response(
            {
                "message": "Account scheduled for deactivation in 24 hours.",
                "deactivated_at": sub.deactivated_at.isoformat(),
            }
        )


class CancelTerminationView(APIView):
    """POST /api/account/cancel-termination/ — cancel soft delete."""

    permission_classes = [AllowAny]

    def post(self, request):
        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err

        sub, _ = Subscription.objects.get_or_create(email=email)

        if not sub.deactivated_at:
            return Response({"message": "No pending termination."})

        sub.deactivated_at = None
        sub.save(update_fields=["deactivated_at"])
        logger.info("Account termination cancelled for %s", email)

        return Response({"message": "Termination cancelled. Your account is active."})


class DeleteAccountView(APIView):
    """POST /api/account/delete/ — hard delete account and all data.

    Removes the Django User row plus every email-keyed table so the account
    cannot be silently restored when the user signs in again. Financial-trail
    rows (Partner with commissions, PartnerCommission.referee_email) are
    anonymized rather than deleted to preserve audit history.

    Note: better-auth's own user/session/account tables live on the FE side;
    the FE handler calls authClient.deleteUser() before hitting this endpoint.
    """

    permission_classes = [AllowAny]

    def post(self, request):
        # Delete the *verified* caller's account (JWT); legacy ?email= until enforcement
        # is on. Without this, anyone could delete any account by naming its email.
        email, err = resolve_request_email(request)
        if err:
            return err
        confirm = request.data.get("confirm", "").lower().strip()

        if confirm != "delete my account":
            return Response(
                {"error": "Please type 'delete my account' to confirm."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # The emailed code proves the person at the keyboard controls this inbox.
        problem = code_problem(email, ACCOUNT_PURPOSE, request.data.get("code"))
        if problem is not None:
            return problem

        from django.db import models, transaction

        from apps.analyzer.models import AnalysisRun
        from apps.organizations.models import Organization
        from apps.partners.models import (
            Partner,
            PartnerAttribution,
            PartnerCommission,
            PartnerPayout,
        )
        from apps.referrals.models import Referral, ReferralCode, ReferralReward
        from apps.visibility.models import VisibilityCheck

        from .models import AccountProfile, AgencyMembership, DeletionCode, User

        # Stable anonymized email for financial-trail rows (Partner.email is
        # unique, so we need a deterministic non-colliding placeholder).
        anon_suffix = hashlib.sha256(email.encode()).hexdigest()[:12]
        anon_email = f"deleted+{anon_suffix}@signalor.local"

        counts: dict[str, int] = {}

        try:
            with transaction.atomic():
                # PartnerCommission referee_email — anonymize (preserve commission ledger)
                counts["partner_commissions_anonymized"] = PartnerCommission.objects.filter(
                    referee_email=email
                ).update(referee_email=anon_email)

                counts["partner_attributions"], _ = PartnerAttribution.objects.filter(email=email).delete()

                # If user is a Partner: anonymize when a financial trail exists
                # (commissions or payouts both PROTECT the Partner and would block a
                # hard delete), else hard-delete.
                try:
                    partner = Partner.objects.get(email=email)
                    has_ledger = (
                        PartnerCommission.objects.filter(partner=partner).exists()
                        or PartnerPayout.objects.filter(partner=partner).exists()
                    )
                    if has_ledger:
                        partner.email = anon_email
                        partner.status = Partner.Status.TERMINATED
                        partner.save(update_fields=["email", "status"])
                        counts["partner_anonymized"] = 1
                    else:
                        partner.delete()
                        counts["partner_deleted"] = 1
                except Partner.DoesNotExist:
                    pass

                counts["referrals"], _ = Referral.objects.filter(
                    models.Q(referrer_email=email) | models.Q(referee_email=email)
                ).delete()
                counts["referral_codes"], _ = ReferralCode.objects.filter(owner_email=email).delete()
                counts["referral_rewards"], _ = ReferralReward.objects.filter(referrer_email=email).delete()

                counts["visibility_checks"], _ = VisibilityCheck.objects.filter(email=email).delete()

                # GitHub agent rows — delete through the ORM *before* their org/run
                # so a stale DB-level FK constraint on github_agent_* (observed as an
                # IntegrityError in this environment) can't block the org/run cascade.
                from apps.github_agent.models import (  # noqa: PLC0415
                    GithubFixJob,
                    GithubInstallation,
                )

                counts["github_fix_jobs"], _ = GithubFixJob.objects.filter(
                    models.Q(analysis_run__email=email)
                    | models.Q(installation__organization__owner_email=email)
                ).delete()
                counts["github_installations"], _ = GithubInstallation.objects.filter(
                    organization__owner_email=email
                ).delete()

                # Analysis runs cascade to PromptTrack, Recommendation, Competitor,
                # AutoFixJob, SchemaWatch, RankAudit, ChatMessage, etc.
                counts["analysis_runs"], _ = AnalysisRun.objects.filter(email=email).delete()

                # Organizations cascade to Integration, ApiKey, Webhook,
                # public_api_usage, scheduled analyses, etc.
                counts["organizations"], _ = Organization.objects.filter(owner_email=email).delete()

                counts["invoice_records"], _ = InvoiceRecord.objects.filter(email=email).delete()

                # filter().delete() (not .get()) — a duplicate subscription row would
                # otherwise raise MultipleObjectsReturned and roll back the whole delete.
                counts["subscription"], _ = Subscription.objects.filter(email=email).delete()

                # Email-keyed identity rows (no FK, so they don't block — but leaving
                # them orphans the account's profile and any agency memberships,
                # including teams this owner ran).
                counts["account_profile"], _ = AccountProfile.objects.filter(email=email).delete()
                counts["deletion_codes"], _ = DeletionCode.objects.filter(email=email).delete()
                counts["agency_memberships"], _ = AgencyMembership.objects.filter(
                    models.Q(agency_email=email) | models.Q(member_email=email)
                ).delete()

                # A staff member's console access (admin.signalor.ai) lives on this same
                # row, because there is one User per email. Deleting the customer account
                # must not delete the console account: clear the customer-side fields and
                # keep the row, with its staff flag and password.
                counts["staff_account_kept"] = User.objects.filter(email__iexact=email, is_staff=True).update(
                    profile_photo_key="", phone_number="", has_seen_product_tour=False
                )
                # Everyone else: the User row itself — without this the account silently
                # restores on next sign-in. This was the original bug.
                counts["user"], _ = User.objects.filter(email=email, is_staff=False).delete()
        except OrganizationDeletionBlocked as exc:
            # The whole deletion rolled back: nothing of the account was deleted.
            logger.info("Account delete refused for %s: a brand has unresolved sends", email)
            return Response(exc.detail, status=status.HTTP_409_CONFLICT)
        except Exception as exc:
            # Log the full cause, and return the exception detail so a blocking
            # record is diagnosable from the response (this is the caller deleting
            # their own account, behind a typed confirmation).
            logger.exception("Account delete failed for %s (partial counts: %s)", email, counts)
            return Response(
                {
                    "error": "Could not delete the account. Please contact support.",
                    "detail": f"{type(exc).__name__}: {exc}"[:600],
                },
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )

        logger.info("Account permanently deleted for %s: %s", email, counts)

        return Response(
            {
                "message": "Account permanently deleted.",
                "deleted": counts,
            }
        )


def _get_or_provision_user(email):
    """Return the Django ``User`` for ``email``, creating it on demand.

    Identity lives in the better-auth session; the Django ``User`` row is a
    secondary app-data store (profile photo, phone, tour flag) that may not
    exist yet for an authenticated email. Mirror the ``Subscription``
    get_or_create pattern so profile writes don't 404 for a real user.
    """
    from .models import User

    user, created = User.objects.get_or_create(email=email, defaults={"username": email})
    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    return user


AGENCY_PROFILE_FIELDS = ("agency_name", "role")
_PROFILE_LIMITS = {"first_name": 30, "last_name": 30, "phone_number": 32, "agency_name": 255, "role": 100}


def _profile_problem(data) -> str | None:
    """Why the submitted profile can't be saved, in words for the person editing it."""
    for field, limit in _PROFILE_LIMITS.items():
        value = data.get(field)
        if value is None:
            continue
        if not isinstance(value, str) or len(value.strip()) > limit:
            return f"{field.replace('_', ' ').capitalize()} can be up to {limit} characters."
    return None


def _save_agency_details(email: str, data) -> list[str]:
    """Agency name and role, kept only for agency accounts. Returns what changed."""
    from .models import AccountProfile

    account = AccountProfile.objects.filter(
        email=email, account_type=AccountProfile.AccountType.AGENCY
    ).first()
    if account is None:
        return []
    changed = [
        f for f in AGENCY_PROFILE_FIELDS if f in data and getattr(account, f) != (data.get(f) or "").strip()
    ]
    for field in changed:
        setattr(account, field, (data.get(field) or "").strip())
    if changed:
        account.save(update_fields=changed)
    return changed


class ProfileView(APIView):
    """GET /api/account/profile/?email= — user-editable profile fields.

    Returns the user-uploaded B2 photo URL when present; the caller is
    responsible for falling back to the Google OAuth photo from the
    better-auth session when ``photo_url`` is null.
    """

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        from .models import AccountProfile, User
        from .profile_storage import is_b2_enabled, photo_url

        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err

        user = User.objects.filter(email=email).first()
        account = AccountProfile.objects.filter(email=email).first()
        started = [r.created_at for r in (account, Subscription.objects.filter(email=email).first()) if r]
        if user:
            started.append(user.date_joined)
        photo_key = user.profile_photo_key if user else ""
        return Response(
            {
                "email": email,
                "first_name": user.first_name if user else "",
                "last_name": user.last_name if user else "",
                "phone_number": (user.phone_number or "") if user else "",
                "photo_url": photo_url(photo_key) if photo_key else None,
                # False when the server has nowhere to keep photos, so the page hides the button.
                "photo_upload_available": is_b2_enabled(),
                "has_seen_product_tour": bool(user and user.has_seen_product_tour),
                "account_type": get_account_type(email),
                "agency_name": account.agency_name if account else "",
                "role": account.role if account else "",
                # The oldest record of the account; null when nothing is stored yet.
                "member_since": min(started).isoformat() if started else None,
            }
        )

    def patch(self, request):
        """Update editable name / phone fields. Email is identity, not editable here."""
        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err

        problem = _profile_problem(request.data)
        if problem:
            return Response({"error": problem}, status=status.HTTP_400_BAD_REQUEST)

        user = _get_or_provision_user(email)

        changed = _save_agency_details(email, request.data)
        for field in ("first_name", "last_name", "phone_number"):
            if field in request.data:
                value = (request.data.get(field) or "").strip()
                if getattr(user, field) != value:
                    setattr(user, field, value)
                    changed.append(field)
        # Boolean flag — coerce truthy rather than .strip() it as a string.
        if "has_seen_product_tour" in request.data:
            value = bool(request.data.get("has_seen_product_tour"))
            if user.has_seen_product_tour != value:
                user.has_seen_product_tour = value
                changed.append("has_seen_product_tour")
        user_fields = [f for f in changed if f not in AGENCY_PROFILE_FIELDS]
        if user_fields:
            user.save(update_fields=user_fields)
        return Response({"updated": changed})


class ProfilePhotoView(APIView):
    """POST/DELETE /api/account/profile/photo/ — upload or remove a profile photo.

    POST is multipart/form-data with ``email`` and a ``photo`` file part.
    On success, returns the fresh pre-signed URL so the UI can render
    immediately without a follow-up GET.
    """

    permission_classes = [AllowAny]
    # The project's global DRF config only enables JSONParser; a file upload
    # needs multipart, so opt this view into the form parsers explicitly.
    parser_classes = [MultiPartParser, FormParser]

    def post(self, request):
        from .profile_storage import delete_photo, is_b2_enabled, photo_url, upload_photo

        if not is_b2_enabled():
            return Response(
                {"error": "Photo uploads are not configured on this server."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err

        user = _get_or_provision_user(email)

        photo = request.FILES.get("photo")
        if not photo:
            return Response(
                {"error": "Missing 'photo' file part."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = photo.read()
        new_key, err = upload_photo(user.id, data, photo.content_type or "")
        if not new_key:
            return Response({"error": err or "Upload failed."}, status=status.HTTP_400_BAD_REQUEST)

        # Best-effort clean up the previous photo so we don't accumulate orphans.
        old_key = user.profile_photo_key
        user.profile_photo_key = new_key
        user.save(update_fields=["profile_photo_key"])
        if old_key and old_key != new_key:
            delete_photo(old_key)

        return Response({"photo_url": photo_url(new_key)})

    def delete(self, request):
        from .models import User
        from .profile_storage import delete_photo

        email, err = resolve_request_email(request, require_verified=True)
        if err:
            return err

        try:
            user = User.objects.get(email=email)
        except User.DoesNotExist:
            # No row, nothing to remove — succeed idempotently.
            return Response({"photo_url": None})

        if user.profile_photo_key:
            delete_photo(user.profile_photo_key)
            user.profile_photo_key = ""
            user.save(update_fields=["profile_photo_key"])

        return Response({"photo_url": None})
