"""Three free months of Self-Serve for an account's first analysis.

A new signup has no ``Subscription`` row, so the analysis gate would send them to
checkout before they have seen any value. The first analysis from such an account
creates a card-less ``trialing`` row that ends on its own after ``GRANT_DAYS``.

Abuse rules: one grant per email (the row's existence) and one per website, so a
fresh address cannot re-use a site that already had its free months. Agencies and
internal emails never receive one.
"""

from __future__ import annotations

from datetime import timedelta
from urllib.parse import urlparse

from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import Subscription
from .subscription_utils import (
    SELF_SERVE_ACCOUNT_TYPES,
    get_account_type,
    is_internal_email,
    is_subscription_enforcement_enabled,
)

GRANT_DAYS = 90
# New accounts no longer get the 90 days: they run one free analysis instead (apps.analyzer.free_analysis).
# Grants already given keep their dates; this switch only stops new ones.
GRANT_ENABLED = False
SITE_USED_MESSAGE = "The free plan has already been used for this website. Subscribe to run an analysis."


def site_key(url: str) -> str:
    """The website a URL belongs to: lower-case host without ``www.``, '' when unreadable."""
    raw = (url or "").strip()
    if not raw:
        return ""
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    return (parsed.hostname or "").lower().removeprefix("www.")


def is_free_grant_eligible(email: str) -> bool:
    """True for a new individual account that has never had a subscription row."""
    email = (email or "").strip().lower()
    if (
        not GRANT_ENABLED
        or not email
        or is_internal_email(email)
        or not is_subscription_enforcement_enabled()
    ):
        return False
    if get_account_type(email) not in SELF_SERVE_ACCOUNT_TYPES:
        return False
    return not Subscription.objects.filter(email=email).exists()


def try_free_grant(email: str, url: str) -> tuple[bool, str]:
    """Give the account its free months for this website.

    Returns ``(granted, reason)``. ``reason`` is only set when the website already
    had a grant, so the caller can tell the user why; ineligible accounts get
    ``(False, "")`` and fall through to the normal "subscription required" answer.
    """
    email = (email or "").strip().lower()
    site = site_key(url)
    if not site or not is_free_grant_eligible(email):
        return False, ""
    if Subscription.objects.filter(free_grant_site=site).exists():
        return False, SITE_USED_MESSAGE
    try:
        with transaction.atomic():
            Subscription.objects.create(
                email=email,
                plan=Subscription.Plan.STARTER,
                status=Subscription.Status.TRIALING,
                current_period_end=timezone.now() + timedelta(days=GRANT_DAYS),
                free_grant_site=site,
            )
    except IntegrityError:
        return False, ""
    return True, ""
