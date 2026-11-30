"""Weekly AI mentions refresh for active brands (schedule weekly).

Active = a completed analysis in the last 30 days. Brands refreshed in the last 6
days are skipped, and the run stops once today's budget is reached. Old question
rows are pruned; snapshot totals are kept for the trend."""

from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization
from apps.signals.mentions.service import budget_usd, is_configured, spent_today, start_refresh
from apps.signals.models import AiMentionQuestion, AiMentionSnapshot

ACTIVE_WITHIN = timedelta(days=30)
SKIP_WITHIN = timedelta(days=6)
KEEP_QUESTIONS_FOR = timedelta(weeks=12)


def due_orgs():
    now = timezone.now()
    active = AnalysisRun.objects.filter(
        status=AnalysisRun.Status.COMPLETE, created_at__gte=now - ACTIVE_WITHIN
    )
    recent = AiMentionSnapshot.objects.filter(created_at__gte=now - SKIP_WITHIN, calls__gt=0)
    return (
        Organization.objects.filter(id__in=active.values("organization_id"))
        .exclude(id__in=recent.values("organization_id"))
        .order_by("id")
    )


def prune() -> int:
    cutoff = timezone.now() - KEEP_QUESTIONS_FOR
    deleted, _ = AiMentionQuestion.objects.filter(snapshot__created_at__lt=cutoff).delete()
    return deleted


class Command(BaseCommand):
    help = "Refresh AI mentions (DataForSEO LLM Mentions) for active brands, within the daily budget."

    def handle(self, *args, **options):
        pruned = prune()
        if not is_configured():
            self.stdout.write("DataForSEO isn't configured; nothing refreshed.")
            return
        done = 0
        for org in due_orgs():
            if spent_today() >= budget_usd():
                self.stdout.write("Daily budget reached; the rest wait for the next run.")
                break
            start_refresh(org, background=False)
            done += 1
        self.stdout.write(
            f"Refreshed {done} brand(s); pruned {pruned} old question row(s); spent ${spent_today()} today."
        )
