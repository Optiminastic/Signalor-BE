"""Seven-day free trial: the on/off switch, who may start one, and payload helpers.

The switch is read at call time so a Coolify change plus a restart is enough,
and tests can patch the environment.
"""

from __future__ import annotations

import os
from datetime import datetime

from dateutil.parser import parse as parse_date

from .models import Subscription
from .subscription_utils import is_internal_email

TRIAL_ENV = "TRIAL_PERIOD_DAYS"
MAX_TRIAL_DAYS = 30
TRIAL_METADATA_KEY = "trial"
TRIAL_METADATA_VALUE = "1"
# Payment fields only. ``recurring_pre_tax_amount`` is the plan price and is
# present on a trial start that charged nothing, so it must not count.
PAYMENT_AMOUNT_KEYS = ("total_amount", "amount")


def trial_period_days() -> int:
    """Configured trial length, or 0 when trials are off or the value is invalid."""
    raw = os.getenv(TRIAL_ENV, "").strip()
    try:
        days = int(raw)
    except ValueError:
        return 0
    return days if 0 < days <= MAX_TRIAL_DAYS else 0


def is_trial_eligible(email: str) -> bool:
    """True for an account that has never had a Dodo or legacy Stripe subscription."""
    email = (email or "").strip().lower()
    if not email or is_internal_email(email):
        return False
    sub = Subscription.objects.filter(email=email).first()
    if sub is None:
        return True
    billing_ids = (
        sub.payment_subscription_id,
        sub.payment_customer_id,
        sub.stripe_subscription_id,
        sub.stripe_customer_id,
    )
    return not any(billing_ids)


def trial_days_for(email: str) -> int:
    """Trial length to offer this account, 0 when none."""
    days = trial_period_days()
    return days if days and is_trial_eligible(email) else 0


def payment_amount(data: dict) -> int | None:
    """Amount charged in minor units, or None when the payload does not say."""
    for key in PAYMENT_AMOUNT_KEYS:
        value = data.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int | float):
            return int(value)
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
    return None


def period_end(data: dict) -> datetime | None:
    """The webhook's ``next_billing_date`` as a datetime, or None."""
    raw = data.get("next_billing_date")
    if not raw:
        return None
    try:
        return parse_date(raw)
    except (ValueError, TypeError):
        return None


def is_trial_start(metadata: object, sub: Subscription) -> bool:
    """True for the first event of a trial checkout, before any money has moved.

    The trial flag stays on the subscription's metadata for good, so it alone is
    not enough: once a charge has landed, a later ``subscription.active`` (for
    example after a payment hold) is a normal activation.
    """
    if not isinstance(metadata, dict) or metadata.get(TRIAL_METADATA_KEY) != TRIAL_METADATA_VALUE:
        return False
    return sub.status != Subscription.Status.ACTIVE and not sub.last_invoice_payment_id
