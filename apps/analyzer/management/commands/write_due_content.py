"""Write calendar entries due by tomorrow, so they're ready to review on their day.

Run hourly (registered in the analyzer scheduler); safe to run more often since
only queued entries are picked up.
"""

from django.core.management.base import BaseCommand

from apps.analyzer.services.content_calendar import write_due


class Command(BaseCommand):
    help = "Write queued Content calendar entries that are due by tomorrow."

    def handle(self, *args, **options):
        written = write_due()
        self.stdout.write(f"Wrote {written} calendar entries.")
