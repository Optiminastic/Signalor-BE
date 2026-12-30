"""The monthly allowance of AI-written outreach and forum-reply drafts, per brand.

One allowance covers both kinds of draft: editorial pitch emails the agent prepares and
the suggested Reddit and Quora replies. It is a plan limit
(``max_outreach_drafts_per_month``), counted over the trailing 30 days like the other
count quotas, so unused drafts never roll over.

0 means uncapped, and it is 0 for every plan until a plan sets it (for example
``OUTREACH_DRAFTS_MONTHLY_STARTER=5``), so adding this changes nothing by itself.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta

from django.utils import timezone

from apps.accounts.subscription_utils import (
    QUOTA_WINDOW_DAYS,
    get_plan_limits,
    is_internal_email,
    is_plan_limits_enforcement_enabled,
)
from apps.organizations.models import Organization

from ...models import GrowthAction, ReplyGeneration

LIMIT_KEY = "max_outreach_drafts_per_month"


@dataclass(frozen=True)
class Allowance:
    """Where a brand stands. ``cap`` 0 means no monthly limit applies."""

    cap: int
    used: int

    @property
    def remaining(self) -> int | None:
        return None if self.cap == 0 else max(0, self.cap - self.used)

    @property
    def exhausted(self) -> bool:
        return self.cap > 0 and self.used >= self.cap

    def as_dict(self) -> dict:
        return {"cap": self.cap, "used": self.used, "remaining": self.remaining}


def drafts_used(organization: Organization) -> int:
    """Pitch emails prepared plus reply drafts written in the last 30 days."""
    since = timezone.now() - timedelta(days=QUOTA_WINDOW_DAYS)
    pitches = GrowthAction.objects.filter(
        organization=organization,
        kind=GrowthAction.Kind.SEND_OUTREACH_EMAIL,
        created_at__gte=since,
    ).count()
    replies = ReplyGeneration.objects.filter(organization=organization, created_at__gte=since).count()
    return pitches + replies


def monthly_cap(organization: Organization) -> int:
    """The brand's monthly draft cap, 0 when it has none (internal accounts, limits off, plan sets none)."""
    email = organization.owner_email
    if is_internal_email(email) or not is_plan_limits_enforcement_enabled():
        return 0
    return int(get_plan_limits(email).get(LIMIT_KEY, 0) or 0)


def allowance(organization: Organization) -> Allowance:
    cap = monthly_cap(organization)
    return Allowance(cap=cap, used=drafts_used(organization) if cap else 0)


def limit_message(current: Allowance) -> str:
    return (
        f"You have used your {current.cap} outreach and reply drafts for this month. "
        "The allowance renews as older drafts pass 30 days."
    )
