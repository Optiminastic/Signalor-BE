"""Run the staff console's alert rules. Schedule every 15 minutes.

    python manage.py check_console_alerts            # open/refresh/resolve, email new ones
    python manage.py check_console_alerts --dry-run  # print what is wrong, change nothing

Safe to run concurrently or repeatedly: one open alert per condition.
"""

from django.core.management.base import BaseCommand

from apps.admin_console.services import alerts


class Command(BaseCommand):
    help = "Evaluate admin console alert rules (idempotent)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run", action="store_true", help="List findings without saving or emailing."
        )
        parser.add_argument("--no-email", action="store_true", help="Save alerts but do not email.")

    def handle(self, *args, **opts):
        found = alerts.findings()
        for f in found:
            self.stdout.write(f"[{f.severity}] {f.title}: {f.detail}")
        if opts["dry_run"]:
            self.stdout.write(f"{len(found)} finding(s); dry run, nothing saved.")
            return
        result = alerts.evaluate(found, notify=not opts["no_email"])
        self.stdout.write(
            self.style.SUCCESS(
                f"opened={result['opened']} refreshed={result['refreshed']} resolved={result['resolved']} open={result['open']}"
            )
        )
