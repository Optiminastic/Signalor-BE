"""Write the admin console's daily business metrics.

    python manage.py snapshot_console_metrics              # yesterday (UTC), run nightly
    python manage.py snapshot_console_metrics --date 2026-11-30
    python manage.py snapshot_console_metrics --backfill 90

Re-running is safe: each day's row is upserted. Point-in-time values
(customers, paying, MRR) are only recorded for yesterday's run, because they
cannot be reconstructed for an earlier day; backfilled rows leave them empty.
"""

from datetime import date, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.admin_console.selectors.metrics import snapshot

MAX_BACKFILL_DAYS = 400


class Command(BaseCommand):
    help = "Record yesterday's business metrics for the staff console (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--date", help="UTC day to compute, YYYY-MM-DD (flows only unless it is yesterday)."
        )
        parser.add_argument("--backfill", type=int, default=0, help="Also recompute this many earlier days.")

    def handle(self, *args, **opts):
        yesterday = timezone.now().date() - timedelta(days=1)
        if opts["date"]:
            try:
                target = date.fromisoformat(opts["date"])
            except ValueError as exc:
                raise CommandError("--date must be YYYY-MM-DD") from exc
            if target > yesterday:
                raise CommandError("Only finished days can be recorded; pick yesterday or earlier.")
        else:
            target = yesterday
        backfill = opts["backfill"]
        if not 0 <= backfill <= MAX_BACKFILL_DAYS:
            raise CommandError(f"--backfill must be between 0 and {MAX_BACKFILL_DAYS}")

        for offset in range(backfill, -1, -1):
            day = target - timedelta(days=offset)
            row = snapshot(day, with_point_in_time=(day == yesterday))
            self.stdout.write(
                f"{day}: signups={row.signups} analyses={row.analyses} "
                f"llm=${row.llm_cost_usd:.2f} revenue=GBP {row.revenue_gbp:.2f}"
            )
        self.stdout.write(self.style.SUCCESS(f"Recorded {backfill + 1} day(s)."))
