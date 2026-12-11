"""Put the plain wording on Site Audit recommendations and open Actions saved before it existed.

Run once after deploying the plain-language catalogue:
    python manage.py reword_site_audit_actions --dry-run   # counts only
    python manage.py reword_site_audit_actions
New analyses get the wording on their own; this only updates what was saved before.
"""

from django.core.management.base import BaseCommand

from apps.analyzer.site_audit.reword_existing import reword_existing


class Command(BaseCommand):
    help = "Reword saved Site Audit recommendations and open Actions in plain language."

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true", help="Count the changes without saving them.")
        parser.add_argument(
            "--no-ai", action="store_true", help="Skip the AI rewrite of uncatalogued findings."
        )

    def handle(self, *args, **options):
        totals = reword_existing(dry_run=options["dry_run"], use_ai=not options["no_ai"])
        prefix = "Would reword" if options["dry_run"] else "Reworded"
        self.stdout.write(
            f"{prefix} {totals.reworded} recommendation(s); merged {totals.merged}; "
            f"removed {totals.removed} informational; left {totals.unchanged} unchanged; "
            f"deleted {totals.actions_deleted} untouched action(s)."
        )
