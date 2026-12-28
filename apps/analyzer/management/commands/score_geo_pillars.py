"""Measure the ten GEO pillars for one finished analysis, without re-running it.

    python manage.py score_geo_pillars <run-slug>

Reads the site, makes one model call and may make one paid backlink lookup."""

from __future__ import annotations

from django.core.management.base import BaseCommand, CommandError

from apps.analyzer.models import AnalysisRun
from apps.analyzer.services.geo_pillars.runner import score_run


class Command(BaseCommand):
    help = "Measure the ten GEO pillars for one finished analysis."

    def add_arguments(self, parser):
        parser.add_argument("slug")

    def handle(self, *args, **options):
        run = AnalysisRun.objects.filter(slug=options["slug"]).first()
        if run is None:
            raise CommandError("No analysis with that slug.")
        score = score_run(run.pk, force=True)
        self.stdout.write(f"{run.url}: {score.value} of 100, {score.measured_points} points measured")
        for p in score.pillars:
            shown = "not measured" if p["points"] is None else f"{p['points']}/{p['max']}"
            self.stdout.write(f"  {p['label']}: {shown} {p['reason']}")
