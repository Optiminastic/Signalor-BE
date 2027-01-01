"""Deleting a customer account from the console. The person's own staff account is never touched.

The checks answer straight away; the delete itself runs in the background, because an account
with many analyses can take longer than a page should wait. Its progress is kept in the cache."""

from __future__ import annotations

import logging
import time

from django.core.cache import cache
from django.db import connection

from apps.accounts.account_deletion import delete_account_data
from apps.accounts.models import Subscription
from apps.organizations.exceptions import OrganizationDeletionBlocked
from shared.exceptions import AppError, ForbiddenError, NotFoundError, ValidationError

from ..models import AdminAuditLog
from ..selectors import auth_directory
from ..selectors.user_detail import account_exists
from . import audit
from .deletion_timer import StatementTimer
from .team import is_admin

logger = logging.getLogger("apps")

RUNNING, FAILED, DONE = "running", "failed", "done"
RUNNING_SECONDS = 30 * 60  # the job's own time limit
FINISHED_SECONDS = 10 * 60
BUSY = "A brand is sending something. Try again later."
CRASHED = "Failed, nothing was removed. Try again."


class CannotDeleteYet(AppError):
    status_code = 409
    default_code = "cannot_delete_yet"


class CannotStart(AppError):
    status_code = 503
    default_code = "cannot_start"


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


def _key(email: str) -> str:
    return f"admin_console:deletion:{email}"


def _save(email: str, state: str, error: str = "") -> None:
    seconds = RUNNING_SECONDS if state == RUNNING else FINISHED_SECONDS
    cache.set(_key(email), {"state": state, "error": error}, seconds)


def deletion_state(email: str) -> dict:
    """``state`` is running, failed (with ``error``), done, or none when nothing was asked for."""
    found = cache.get(_key(email)) or {"state": "none", "error": ""}
    if found["state"] == DONE:
        # The website removes the sign-in itself, maybe after the list was last read.
        cache.delete(auth_directory.CACHE_KEY)
    return found


def unfinished_deletions(emails: list[str]) -> dict[str, dict]:
    """{email: state} for accounts being deleted now, or whose delete just failed."""
    found = cache.get_many([_key(e) for e in emails])
    return {e: found[_key(e)] for e in emails if found.get(_key(e), {}).get("state") in (RUNNING, FAILED)}


def start_deletion(actor, email: str, *, confirm: str, reason: str, ip: str | None = None) -> dict:
    """Admins only. ``confirm`` must repeat the email. Queues the delete and returns its state."""
    if not is_admin(actor):
        raise ForbiddenError("Only admins can delete accounts.")
    if (confirm or "").strip().lower() != email:
        raise ValidationError("Type the account's email to confirm.")
    if deletion_state(email)["state"] == RUNNING:
        return deletion_state(email)
    if not account_exists(email):
        raise NotFoundError("No account with that email.")
    if _still_billed(email):
        raise CannotDeleteYet(
            "This customer has a running subscription. Cancel it in Dodo first, then delete."
        )
    from ..celery_tasks import delete_customer_task

    _save(email, RUNNING)
    try:
        delete_customer_task.delay(email, actor.email or actor.get_username(), reason, ip)
    except Exception as exc:
        logger.exception("admin_console: could not queue an account deletion")
        cache.delete(_key(email))
        raise CannotStart("The delete could not be started. Try again in a minute.") from exc
    return deletion_state(email)


def run_deletion(email: str, actor_email: str, reason: str, ip: str | None) -> None:
    """The background job. Does nothing unless this delete is still the one being waited for, so
    a job delivered twice or very late can't remove an account the person has made since."""
    if deletion_state(email)["state"] != RUNNING:
        return
    timer, started = StatementTimer(), time.monotonic()
    try:
        with connection.execute_wrapper(timer):
            counts = delete_account_data(email)
    except OrganizationDeletionBlocked:
        _save(email, FAILED, BUSY)
        return
    except Exception:
        logger.exception("admin_console: account deletion failed")
        _save(email, FAILED, CRASHED)
        return
    logger.info("account deleted in %.1fs; %s", time.monotonic() - started, timer.summary())
    audit.record(
        actor_email=actor_email,
        action=AdminAuditLog.Action.ACCOUNT_DELETED,
        target=email,
        detail={"reason": reason, "deleted": {k: v for k, v in counts.items() if v}},
        ip=ip,
    )
    cache.delete(auth_directory.CACHE_KEY)
    _save(email, DONE)
