"""Record that a customer was blocked by a limit. Telemetry only.

``record`` must never change what the caller does: it swallows every error and
de-duplicates through the cache so a polling client cannot write a row per poll.
``records_block`` wraps a ``(reached, message)`` limit check so every block it
returns is recorded without touching the views that call it.
"""

from __future__ import annotations

import functools
import logging

from django.core.cache import cache

logger = logging.getLogger("apps")

DEDUPE_SECONDS = 10 * 60
# Not a limit: the caller forgot the email. Never worth a row.
_IGNORED_MESSAGES = {"Email is required.", "No brand linked to this run."}


def record(email: str | None, limit_key: str, message: str = "", organization_id: int | None = None) -> None:
    account = (email or "").strip().lower()
    if not account or message in _IGNORED_MESSAGES:
        return
    try:
        from .subscription_utils import is_internal_email

        if is_internal_email(account):
            return
        if not cache.add(f"limit_block:{account}:{limit_key}", "1", DEDUPE_SECONDS):
            return
        from .models import LimitBlockEvent

        LimitBlockEvent.objects.create(
            email=account, limit_key=limit_key, message=(message or "")[:300], organization_id=organization_id
        )
    except Exception:  # noqa: BLE001 - telemetry must never break enforcement
        logger.warning("limit block record failed for %s/%s", account, limit_key, exc_info=True)


def records_block(limit_key: str, *, org_arg: bool = False):
    """``org_arg``: the check's second positional argument is the brand (Organization)."""

    def decorate(fn):
        @functools.wraps(fn)
        def wrapper(email, *args, **kwargs):
            result = fn(email, *args, **kwargs)
            try:
                reached, message = result
            except (TypeError, ValueError):
                return result
            if reached:
                org = (args[0] if args else kwargs.get("organization")) if org_arg else None
                record(email, limit_key, message, getattr(org, "pk", None))
            return result

        return wrapper

    return decorate
