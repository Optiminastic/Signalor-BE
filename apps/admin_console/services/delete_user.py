"""Deleting a customer account from the console. The person's own staff account is never touched."""

from __future__ import annotations

from django.core.cache import cache

from apps.accounts.account_deletion import delete_account_data
from apps.accounts.models import Subscription
from apps.organizations.exceptions import OrganizationDeletionBlocked
from shared.exceptions import AppError, ForbiddenError, NotFoundError, ValidationError

from ..selectors import auth_directory
from ..selectors.user_detail import account_exists
from .team import is_admin


class CannotDeleteYet(AppError):
    status_code = 409
    default_code = "cannot_delete_yet"


BILLED_STATUSES = ("active", "trialing", "past_due")


def _still_billed(email: str) -> bool:
    """Dodo would keep charging: deleting our copy does not cancel the subscription there."""
    return (
        Subscription.objects.filter(
            email__iexact=email, status__in=BILLED_STATUSES, cancel_at_period_end=False
        )
        .exclude(payment_subscription_id="")
        .exists()
    )


def delete_customer(actor, email: str, confirm: str) -> dict[str, int]:
    """Admins only. ``confirm`` must repeat the email. Returns what was removed."""
    if not is_admin(actor):
        raise ForbiddenError("Only admins can delete accounts.")
    if (confirm or "").strip().lower() != email:
        raise ValidationError("Type the account's email to confirm.")
    if not account_exists(email):
        raise NotFoundError("No account with that email.")
    if _still_billed(email):
        raise CannotDeleteYet(
            "This customer has a running subscription. Cancel it in Dodo first, then delete."
        )
    try:
        counts = delete_account_data(email)
    except OrganizationDeletionBlocked as exc:
        raise CannotDeleteYet(
            "One of this customer's brands is sending something right now. Try again later."
        ) from exc
    cache.delete(auth_directory.CACHE_KEY)
    return counts
