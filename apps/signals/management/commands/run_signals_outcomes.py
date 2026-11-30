"""Judge every live fix and content action with the outcome engine and store the result.

    python manage.py run_signals_outcomes [--org ID]

Run nightly. Idempotent: one row per action, updated in place. Reads other apps'
data and writes only ActionOutcome.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.organizations.models import Organization
from apps.signals.ledger.adapters import ADAPTERS
from apps.signals.ledger.build import build_ledger
from apps.signals.models import ActionOutcome
from apps.signals.outcomes import MIN_AGE, classify, judged
from apps.signals.windows import window_rows

LOOKBACK = timedelta(days=180)


def evaluate_org(org: Organization, now: datetime) -> int:
    """Judge the org's live fix/content actions old enough to judge; returns how many."""
    actions = build_ledger(org, now - LOOKBACK, ADAPTERS).actions
    written = 0
    for action in actions:
        if not judged(action) or now - action.live_at < MIN_AGE:
            continue
        verdict = classify(action, window_rows(org, action, now), actions, now)
        ActionOutcome.objects.update_or_create(
            organization=org,
            action_id=action.id,
            defaults={
                "result": str(verdict.result),
                "why": verdict.why[:500],
                "window_days": verdict.window,
                "signal": verdict.signal[:120],
                "before": verdict.before,
                "after": verdict.after,
                "computed_at": now,
            },
        )
        written += 1
    return written


class Command(BaseCommand):
    help = "Judge live Signals actions (fixes and content) and store their outcomes."

    def add_arguments(self, parser):
        parser.add_argument("--org", type=int, help="Only this organization id.")

    def handle(self, *args, org: int | None = None, **options):
        now = timezone.now()
        orgs = Organization.objects.filter(pk=org) if org else Organization.objects.all()
        total = sum(evaluate_org(o, now) for o in orgs.iterator())
        self.stdout.write(f"signals outcomes: {total} actions judged")
