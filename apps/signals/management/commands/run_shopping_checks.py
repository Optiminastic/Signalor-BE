"""Google Shopping checks and Reviews refreshes (DataForSEO, task-based).

Schedule every 10 minutes: collects finished tasks (free) for both features.
Schedule weekly with --weekly: also starts a check for each brand with a finished
product audit and no check in the last 6 days, and a reviews refresh for each
active brand with none in the last 6 days; each within its own daily budget."""

from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization
from apps.signals.models import ProductAudit, ReviewRefresh, ShoppingCheck
from apps.signals.products.google.poll import poll
from apps.signals.products.google.service import CheckRefused, start_check
from apps.signals.reviews import service as reviews

SKIP_WITHIN = timedelta(days=6)
ACTIVE_WITHIN = timedelta(days=30)


def due_orgs():
    recent = ShoppingCheck.objects.filter(created_at__gte=timezone.now() - SKIP_WITHIN)
    audited = ProductAudit.objects.filter(status=ProductAudit.Status.DONE, product_count__gt=0)
    return (
        Organization.objects.filter(id__in=audited.values("organization_id"))
        .exclude(id__in=recent.values("organization_id"))
        .order_by("id")
    )


def due_review_orgs():
    now = timezone.now()
    active = AnalysisRun.objects.filter(
        status=AnalysisRun.Status.COMPLETE, created_at__gte=now - ACTIVE_WITHIN
    )
    recent = ReviewRefresh.objects.filter(created_at__gte=now - SKIP_WITHIN)
    return (
        Organization.objects.filter(id__in=active.values("organization_id"))
        .exclude(id__in=recent.values("organization_id"))
        .order_by("id")
    )


def start_weekly_reviews() -> int:
    started = 0
    for org in due_review_orgs():
        try:
            reviews.check_can_start(org)
        except reviews.RefreshRefused as refused:
            if refused.code in ("budget", "not_configured"):
                break
            continue
        reviews.start_refresh(org, background=False)
        started += 1
    return started


class Command(BaseCommand):
    help = "Collect Google Shopping results; with --weekly, start checks for due brands."

    def add_arguments(self, parser):
        parser.add_argument(
            "--weekly", action="store_true", help="Also start checks for brands that are due."
        )

    def handle(self, *args, **options):
        started = 0
        if options["weekly"]:
            for org in due_orgs():
                try:
                    start_check(org)
                    started += 1
                except CheckRefused as refused:
                    if refused.code in ("budget", "not_configured"):
                        self.stdout.write(f"Stopped: {refused}")
                        break
        started_reviews = start_weekly_reviews() if options["weekly"] else 0
        seen = poll()
        seen_reviews = reviews.poll()
        self.stdout.write(
            f"Started {started} shopping check(s) and {started_reviews} reviews refresh(es); "
            f"looked at {seen} pending listing(s) and {seen_reviews} pending review task(s)."
        )
