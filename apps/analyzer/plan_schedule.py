"""What a brand's plan entitles its analyses to: how often they run, how many prompts they ask
and how many pages they read.

The pricing sheet sells each plan a cadence (every two weeks, weekly, daily) and a number of
prompts (10, 20, 50). Until now every brand was analysed weekly and every analysis asked 6
prompts, whatever had been bought. The plan's figures come from ``apps.accounts.plan_catalogue``,
so there is one place to change them.

Plans from before the catalogue (and internal accounts) keep what they had: weekly, 6 prompts,
100 pages.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.utils import timezone

from apps.accounts import plan_catalogue, result_access
from apps.accounts.subscription_utils import effective_plan_key

from .models import ScheduledAnalysis

Frequency = ScheduledAnalysis.Frequency

DEFAULT_PROMPTS = 6
DEFAULT_PAGES = 100
DEFAULT_FREQUENCY = Frequency.WEEKLY

CADENCE_FREQUENCY = {
    plan_catalogue.CADENCE_BIWEEKLY: Frequency.BIWEEKLY,
    plan_catalogue.CADENCE_WEEKLY: Frequency.WEEKLY,
    plan_catalogue.CADENCE_DAILY: Frequency.DAILY,
}

FREQUENCY_INTERVAL = {
    Frequency.DAILY: timedelta(days=1),
    Frequency.WEEKLY: timedelta(days=7),
    Frequency.BIWEEKLY: timedelta(days=14),
    Frequency.FOUR_WEEKS: timedelta(days=28),
    Frequency.MONTHLY: timedelta(days=30),
    Frequency.QUARTERLY: timedelta(days=90),
}


def _plan_spec(email: str | None) -> plan_catalogue.PlanSpec | None:
    """The catalogue plan the account is paying for, or None without one."""
    if not result_access.has_full_access(email):
        return None
    return plan_catalogue.spec_for(effective_plan_key(email))


def frequency_for(email: str | None) -> str:
    """How often this owner's brands are analysed."""
    spec = _plan_spec(email)
    return CADENCE_FREQUENCY.get(spec.cadence or "", DEFAULT_FREQUENCY) if spec else DEFAULT_FREQUENCY


def prompts_for(email: str | None) -> int:
    """How many prompts one analysis asks for this owner."""
    spec = _plan_spec(email)
    return spec.prompts if spec and spec.prompts else DEFAULT_PROMPTS


def interval_of(frequency: str) -> timedelta:
    return FREQUENCY_INTERVAL.get(frequency, FREQUENCY_INTERVAL[DEFAULT_FREQUENCY])


def pages_for(email: str | None) -> int:
    """How many pages one analysis reads for this owner."""
    if not result_access.has_full_access(email):
        return plan_catalogue.FREE_PAGES
    spec = _plan_spec(email)
    return spec.pages if spec and spec.pages else DEFAULT_PAGES


def may_run_on_schedule(email: str | None) -> bool:
    """Scheduled analyses are part of a paid plan: an account without one gets none."""
    return result_access.has_full_access(email)


def sync_owner_schedules(email: str | None, *, now: datetime | None = None) -> int:
    """Move the owner's brands onto their plan's cadence. Returns how many schedules changed.

    Called when a plan is bought or changed. A brand moving to a faster cadence has its next
    run pulled in to one interval from now; one moving to a slower cadence keeps its next run
    and slows down after it. A one-off schedule is left alone.
    """
    owner = (email or "").strip().lower()
    if not owner:
        return 0
    wanted = frequency_for(owner)
    soonest = (now or timezone.now()) + interval_of(wanted)
    changed = 0
    schedules = ScheduledAnalysis.objects.filter(organization__owner_email__iexact=owner, is_active=True)
    for schedule in schedules.exclude(frequency=Frequency.ONCE).exclude(frequency=wanted):
        schedule.frequency = wanted
        schedule.next_run_at = min(schedule.next_run_at, soonest)
        schedule.save(update_fields=["frequency", "next_run_at", "updated_at"])
        changed += 1
    return changed
