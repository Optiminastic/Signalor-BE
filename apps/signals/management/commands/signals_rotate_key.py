"""Give a brand's tracker a new public key; the old one stops working at once.

    python manage.py signals_rotate_key <organization id>

An operator command on purpose: rotating breaks tracking until the brand installs
the new snippet, so it isn't exposed on the slug-admitted API.
"""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from apps.signals.models import TrackerSite, new_site_key


class Command(BaseCommand):
    help = "Rotate a brand's Signals tracker key (the old key stops working)."

    def add_arguments(self, parser):
        parser.add_argument("organization_id", type=int)

    def handle(self, *args, organization_id: int, **options):
        site = TrackerSite.objects.filter(organization_id=organization_id).first()
        if site is None:
            raise CommandError(f"Organization {organization_id} has no tracker.")
        site.key = new_site_key()
        site.rotated_at = timezone.now()
        site.save(update_fields=["key", "rotated_at", "updated_at"])
        self.stdout.write(f"New key for organization {organization_id}: {site.key}")
