"""
Service authentication for the standalone ``ai-agent-signalor`` frontend.

The browser never calls these endpoints. The frontend's Next.js server checks
the user's better-auth session (same Signalor accounts), then signs each
request with a shared secret that only that server holds:

    X-Growth-Email:     the verified user email
    X-Growth-Timestamp: unix seconds
    X-Growth-Signature: hex HMAC-SHA256(secret, "<ts>.<email>.<METHOD>.<path>")

Signing (instead of sending the raw secret) means a captured request can't be
replayed after the skew window or re-targeted at another endpoint/method.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
import time
from dataclasses import dataclass

from django.conf import settings
from rest_framework.authentication import BaseAuthentication
from rest_framework.exceptions import AuthenticationFailed, PermissionDenied
from rest_framework.permissions import BasePermission

from apps.accounts.agency_utils import writable_owner_emails
from apps.accounts.subscription_utils import (
    effective_plan_key,
    is_plan_limits_enforcement_enabled,
)
from core.auth import platform_viewer

logger = logging.getLogger("apps")
EMAIL_HEADER = "HTTP_X_GROWTH_EMAIL"
TIMESTAMP_HEADER = "HTTP_X_GROWTH_TIMESTAMP"
SIGNATURE_HEADER = "HTTP_X_GROWTH_SIGNATURE"
MAX_CLOCK_SKEW_SECONDS = 300
ELIGIBLE_PLANS = frozenset({"pro", "business"})


@dataclass(frozen=True)
class GrowthPrincipal:
    """The verified caller. Exposes what DRF auth and throttling expect."""

    email: str
    # Set when Signalor staff are viewing a customer's account: ``email`` is then the
    # customer's (so every owner check applies unchanged) and this is the staff member's.
    viewer: str = ""

    @property
    def pk(self) -> str:
        # UserRateThrottle keys on user.pk; the email is unique per account. A staff
        # viewer is limited on their own count, never on the customer's.
        return f"growth:{self.viewer or self.email}"

    @property
    def is_authenticated(self) -> bool:
        return True


def sign_request(secret: str, timestamp: str, email: str, method: str, path: str) -> str:
    message = f"{timestamp}.{email}.{method.upper()}.{path}".encode()
    return hmac.new(secret.encode(), message, hashlib.sha256).hexdigest()


def _check_timestamp(raw: str) -> None:
    try:
        sent_at = int(raw)
    except (TypeError, ValueError) as exc:
        raise AuthenticationFailed("Invalid request timestamp.") from exc
    if abs(time.time() - sent_at) > MAX_CLOCK_SKEW_SECONDS:
        raise AuthenticationFailed("Request timestamp outside the allowed window.")


class GrowthServiceAuthentication(BaseAuthentication):
    def authenticate(self, request):
        secret = getattr(settings, "GROWTH_AGENT_SIGNING_SECRET", "")
        if not secret:
            raise AuthenticationFailed("Growth Agent is not configured.")
        meta = request.META
        email = (meta.get(EMAIL_HEADER) or "").strip().lower()
        timestamp = meta.get(TIMESTAMP_HEADER) or ""
        signature = meta.get(SIGNATURE_HEADER) or ""
        if not email or "@" not in email or not signature:
            raise AuthenticationFailed("Missing Growth Agent credentials.")
        _check_timestamp(timestamp)
        expected = sign_request(secret, timestamp, email, request.method, request.path)
        if not hmac.compare_digest(expected, signature):
            raise AuthenticationFailed("Invalid Growth Agent signature.")
        return _principal(request, email), None

    def authenticate_header(self, request) -> str:
        return "GrowthSignature"


VIEW_ONLY_MESSAGE = "Read-only: you are viewing a customer's account, so nothing can be changed."


def _principal(request, email: str) -> GrowthPrincipal:
    """The caller, or the customer a staff viewer is looking at (reads only).

    Same rule as the rest of the dashboard (``core.auth.platform_viewer``): the header is
    honoured only from an email on the server's viewer list, never for a write, and every
    use is logged. The browser can send the header, so it is never trusted on its own.
    """
    owner = platform_viewer.requested_owner(request)
    if not owner:
        return GrowthPrincipal(email=email)
    if not platform_viewer.is_platform_viewer(email):
        raise PermissionDenied("You can't view another account.")
    if request.method not in platform_viewer.READ_METHODS:
        raise PermissionDenied(VIEW_ONLY_MESSAGE)
    logger.info("growth agent: platform viewer %s read %s as %s", email, request.path, owner)
    return GrowthPrincipal(email=owner, viewer=email)


def owner_has_growth_access(email: str) -> bool:
    """Whether this account's own plan includes the agent: Pro and Max (``business``)
    plans only; internal emails resolve to business."""
    if not is_plan_limits_enforcement_enabled():
        return True
    return effective_plan_key(email) in ELIGIBLE_PLANS


def has_growth_access(email: str) -> bool:
    """Whether the caller can use the agent at all: on their own plan, or on the plan of
    an agency they administer. Which brands they reach is decided separately, per brand
    (``services.programs.managed_organizations``)."""
    return any(owner_has_growth_access(owner) for owner in writable_owner_emails(email))


class HasGrowthAgentPlan(BasePermission):
    message = "The Growth Agent is available on the Pro and Max plans."

    def has_permission(self, request, view) -> bool:
        user = request.user
        return isinstance(user, GrowthPrincipal) and has_growth_access(user.email)
