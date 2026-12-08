"""Sign-up → brand → first analysis → paid, for customers who signed up recently.

The cohort is the console roster, so without the sign-in directory it only
holds people who already did something; the response says so and the UI warns.
"""

from __future__ import annotations

from datetime import timedelta
from statistics import median

from django.db.models import Min
from django.db.models.functions import Lower
from django.utils import timezone

from apps.accounts.models import InvoiceRecord, Subscription
from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization

from .money import PAID_STATUSES
from .users import build_roster, directory_available

STEPS = (
    ("signed_up", "Signed up"),
    ("brand", "Added a brand"),
    ("analysis", "Started an analysis"),
    ("analysis_complete", "Got a finished report"),
    ("paid", "Paid"),
)


def _milestones(emails: set[str]) -> dict[str, dict]:
    """First time each email reached each step, from bulk queries."""
    out: dict[str, dict] = {e: {} for e in emails}
    if not emails:
        return out
    for e, at in (
        Organization.objects.annotate(e=Lower("owner_email"))
        .filter(e__in=emails)
        .values_list("e")
        .annotate(at=Min("created_at"))
    ):
        out[e]["brand"] = at
    runs = AnalysisRun.objects.annotate(e=Lower("email")).filter(e__in=emails)
    for e, at in runs.values_list("e").annotate(at=Min("created_at")):
        out[e]["analysis"] = at
    for e, at in runs.filter(status="complete").values_list("e").annotate(at=Min("created_at")):
        out[e]["analysis_complete"] = at
    for e, at in (
        InvoiceRecord.objects.annotate(e=Lower("email"))
        .filter(e__in=emails, status__in=PAID_STATUSES)
        .values_list("e")
        .annotate(at=Min("created_at"))
    ):
        out[e]["paid"] = at
    # A live subscription with no invoice row yet (webhook ordering) still counts.
    for s in Subscription.objects.annotate(e=Lower("email")).filter(e__in=emails):
        if s.is_active and "paid" not in out[s.e]:
            out[s.e]["paid"] = s.created_at
    return out


def _hours(a, b) -> float | None:
    if a is None or b is None or b < a:
        return None
    return (b - a).total_seconds() / 3600


WEEKS = 8


def _week_start(t):
    return (t - timedelta(days=t.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)


def funnel(days: int = 30) -> dict:
    now = timezone.now()
    since = now - timedelta(days=days)
    first_week = _week_start(now) - timedelta(weeks=WEEKS - 1)
    customers = [r for r in build_roster() if not r.is_internal and r.signed_up_at]
    signed = {r.email.lower(): r.signed_up_at for r in customers if r.signed_up_at >= min(since, first_week)}
    ms = _milestones(set(signed))
    cohort = [e for e, t in signed.items() if t >= since]

    counts = {key: 0 for key, _ in STEPS}
    counts["signed_up"] = len(cohort)
    for e in cohort:
        for key, _ in STEPS[1:]:
            if ms[e].get(key):
                counts[key] += 1

    steps = []
    prev = None
    for key, label in STEPS:
        n = counts[key]
        steps.append(
            {
                "key": key,
                "label": label,
                "count": n,
                "pct_of_signups": round(n / len(cohort) * 100, 1) if cohort else None,
                "pct_of_previous": round(n / prev * 100, 1) if prev else None,
            }
        )
        prev = n

    # Timing needs a real sign-up time; an inferred one (first activity) would read as zero.
    recorded = {r.email.lower() for r in customers if r.signup_is_recorded}

    # Without a sign-in record, the Django account's creation (first login to
    # the backend) is the next-best sign-up time. Reported separately, never
    # mixed into the recorded medians.
    from apps.accounts.models import User

    unrecorded = [e for e in cohort if e not in recorded]
    joined = {
        email.lower(): at
        for email, at in User.objects.filter(email__in=unrecorded, is_staff=False).values_list(
            "email", "date_joined"
        )
        if email
    }

    def med(key: str, starts: dict) -> float | None:
        values = [h for e, t in starts.items() if (h := _hours(t, ms[e].get(key))) is not None]
        return round(median(values), 1) if values else None

    recorded_starts = {e: signed[e] for e in cohort if e in recorded}

    # Weekly cohorts: who signed up each week and how far they have got to date.
    weeks = []
    for w in range(WEEKS):
        start = first_week + timedelta(weeks=w)
        end = start + timedelta(weeks=1)
        members = [e for e, t in signed.items() if start <= t < end]
        weeks.append(
            {
                "week_start": start.date().isoformat(),
                "signups": len(members),
                **{key: sum(1 for e in members if ms[e].get(key)) for key, _ in STEPS[1:]},
            }
        )

    # Signed up 2+ days ago and never started an analysis: the list support can act on.
    stall_before = now - timedelta(days=2)
    stalled = sorted(
        (
            {
                "email": e,
                "signed_up_at": signed[e],
                "stuck_at": "Added a brand" if ms[e].get("brand") else "Signed up",
            }
            for e in cohort
            if not ms[e].get("analysis") and signed[e] <= stall_before
        ),
        key=lambda s: s["signed_up_at"],
        reverse=True,
    )[:25]

    return {
        "days": days,
        "directory_connected": directory_available(),
        "steps": steps,
        "median_hours": {
            "to_brand": med("brand", recorded_starts),
            "to_first_analysis": med("analysis", recorded_starts),
            "to_paid": med("paid", recorded_starts),
        },
        "median_hours_estimated": {
            "to_brand": med("brand", joined),
            "to_first_analysis": med("analysis", joined),
            "to_paid": med("paid", joined),
        },
        "timing_sample": {"recorded": len(recorded_starts), "estimated": len(joined)},
        "weeks": weeks,
        "stalled": stalled,
    }
