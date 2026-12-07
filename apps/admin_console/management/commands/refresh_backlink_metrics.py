"""Fill DataForSEO backlink strength for catalog domains that need it.

Run from cron, e.g. daily: ``python manage.py refresh_backlink_metrics``.
Only domains with no data or data older than 7 days are sent to DataForSEO.
"""

from django.core.management.base import BaseCommand, CommandError

from apps.admin_console.services import backlink_metrics


class Command(BaseCommand):
    help = "Look up DataForSEO backlink metrics for backlink catalog domains with missing or stale data."

    def add_arguments(self, parser):
        parser.add_argument("--vendor", default="", help="Only this vendor's domains (slug).")
        parser.add_argument("--limit", type=int, default=backlink_metrics.MAX_PER_RUN, help="Most domains to look up this run.")

    def handle(self, *args, **opts):
        try:
            result = backlink_metrics.refresh(vendor=opts["vendor"], limit=opts["limit"])
        except (backlink_metrics.MetricsNotConfigured, backlink_metrics.MetricsBusy) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(
            f"Checked {result['checked']} of {result['domains']} domains "
            f"({result['already_fresh']} already fresh, {result['remaining']} left, {result['api_calls']} API calls)."
        )
        if result["error"]:
            raise CommandError(result["error"])
