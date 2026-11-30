"""Google Shopping checks (DataForSEO Merchant, task-based).

Schedule every 10 minutes: collects finished tasks (free) and moves listings on.
Schedule weekly with --weekly: also starts a check for each brand with a finished
product audit and no check in the last 6 days, within the daily budget."""

from __future__ import annotations

from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from apps.organizations.models import Organization
from apps.signals.models import ProductAudit, ShoppingCheck
from apps.signals.products.google.poll import poll
from apps.signals.products.google.service import CheckRefused, start_check

SKIP_WITHIN = timedelta(days=6)


def due_orgs():
    recent = ShoppingCheck.objects.filter(created_at__gte=timezone.now() - SKIP_WITHIN)
    audited = ProductAudit.objects.filter(status=ProductAudit.Status.DONE, product_count__gt=0)
    return (
        Organization.objects.filter(id__in=audited.values("organization_id"))
        .exclude(id__in=recent.values("organization_id"))
        .order_by("id")
    )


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
        seen = poll()
        self.stdout.write(f"Started {started} check(s); looked at {seen} pending listing(s).")
