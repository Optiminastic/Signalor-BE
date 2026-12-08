"""Setting and removing per-account usage limit overrides.

The only writer of ``accounts.UsageLimitOverride``. Every change is validated
here (not in the client) and audit-logged with the before/after values.
"""

from __future__ import annotations

import math
from datetime import datetime

from django.db import transaction
from django.utils import timezone

from apps.accounts.models import UsageLimitOverride
from apps.accounts.subscription_utils import is_internal_email
from shared.exceptions import NotFoundError, ValidationError

from ..models import AdminAuditLog
from ..selectors.user_detail import account_exists
from . import audit

# Upper bounds stop a typo (an extra zero) from silently granting a huge budget.
MAX_VALUES = {
    "max_brands": 1000,
    "max_prompts": 5000,
    "max_analyses_per_month": 1000,
    "max_autofixes_per_month": 10000,
    "max_autofixes_per_day": 1000,
    "max_autofix_regens": 100,
    "max_llm_spend_usd": 5000.0,
}
# Prompt enforcement compares count >= cap, so 0 would mean "no prompts at
# all", not "uncapped" as for every other key. Require at least one.
MIN_VALUES = {"max_prompts": 1}
INTEGER_KEYS = set(MAX_VALUES) - {"max_llm_spend_usd"}


def _validate(limit_key: str, value, reason: str, expires_at: datetime | None) -> float:
    if limit_key not in MAX_VALUES:
        raise ValidationError("Unknown limit.")
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValidationError("Value must be a number.") from exc
    if math.isnan(number) or number < MIN_VALUES.get(limit_key, 0) or number > MAX_VALUES[limit_key]:
        raise ValidationError(
            f"Value must be between {MIN_VALUES.get(limit_key, 0)} and {MAX_VALUES[limit_key]:g}."
        )
    if limit_key in INTEGER_KEYS and not number.is_integer():
        raise ValidationError("Value must be a whole number.")
    reason = (reason or "").strip()
    if len(reason) < 3:
        raise ValidationError("Give a short reason (it is shown in the audit log).")
    if len(reason) > 500:
        raise ValidationError("Reason is too long (max 500 characters).")
    if expires_at is not None and expires_at <= timezone.now():
        raise ValidationError("Expiry must be in the future.")
    return number


def set_override(
    *,
    email: str,
    limit_key: str,
    value,
    reason: str,
    expires_at: datetime | None,
    actor_email: str,
    request=None,
) -> UsageLimitOverride:
    number = _validate(limit_key, value, reason, expires_at)
    if is_internal_email(email):
        raise ValidationError("Internal accounts are already unlimited.")
    if not account_exists(email):
        raise NotFoundError("No account with that email.")

    with transaction.atomic():
        existing = (
            UsageLimitOverride.objects.select_for_update().filter(email=email, limit_key=limit_key).first()
        )
        before = (
            {"value": existing.value, "reason": existing.reason, "expires_at": _iso(existing.expires_at)}
            if existing
            else None
        )
        row, _ = UsageLimitOverride.objects.update_or_create(
            email=email,
            limit_key=limit_key,
            defaults={
                "value": number,
                "reason": reason.strip(),
                "expires_at": expires_at,
                "created_by_email": actor_email,
            },
        )
    audit.record(
        actor_email=actor_email,
        action=AdminAuditLog.Action.OVERRIDE_SET,
        target=email,
        detail={
            "limit_key": limit_key,
            "before": before,
            "after": {"value": number, "reason": reason.strip(), "expires_at": _iso(expires_at)},
        },
        request=request,
    )
    return row


def remove_override(*, email: str, limit_key: str, actor_email: str, request=None) -> None:
    row = UsageLimitOverride.objects.filter(email=email, limit_key=limit_key).first()
    if row is None:
        raise NotFoundError("No override for that limit.")
    before = {"value": row.value, "reason": row.reason, "expires_at": _iso(row.expires_at)}
    row.delete()
    audit.record(
        actor_email=actor_email,
        action=AdminAuditLog.Action.OVERRIDE_REMOVED,
        target=email,
        detail={"limit_key": limit_key, "before": before},
        request=request,
    )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None
