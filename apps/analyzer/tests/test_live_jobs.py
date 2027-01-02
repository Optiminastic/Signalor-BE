"""The analysing screen's live job states: read from the audit, cached, served to the owner."""

from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse

from apps.analyzer.models import AnalysisRun
from apps.analyzer.site_audit import live_jobs
from apps.analyzer.site_audit.runner import _on_progress
from apps.analyzer.tests.auth_helpers import as_verified
from apps.organizations.models import BrandProfile, Organization

ENGINES = ["codoseo", "siteone", "librecrawl", "lighthouse", "geo", "prompts"]
OWNER = "owner@acme.com"


def snap(**over):
    job = {
        "engines": ENGINES,
        "percent": 40,
        "finished": False,
        **{name: {"status": "running"} for name in ENGINES},
        "live": {
            "codoseo": {"fraction": 0.5},
            "siteone": {"fraction": 0.2},
            "librecrawl": {"fraction": 0.4, "done": 38},
            "lighthouse": {"fraction": 0.33, "done": 2},
            "geo": {"fraction": 0.9},
            "prompts": {"fraction": 0.3, "done": 12, "total": 40},
        },
    }
    return {**job, **over}


def by_key(job):
    return {p["key"]: p for p in live_jobs.from_snapshot(job)}


class FromSnapshotTests(SimpleTestCase):
    def test_counts_are_the_audits_own(self):
        parts = by_key(snap())
        self.assertEqual((parts["answers"]["done"], parts["answers"]["total"]), (12, 40))
        self.assertEqual((parts["links"]["done"], parts["links"]["fraction"]), (38, 0.3))
        self.assertIsNone(parts["pages"]["done"])

    def test_a_part_runs_until_all_its_engines_have_finished(self):
        self.assertEqual(by_key(snap(siteone={"status": "done"}))["links"]["state"], "running")
        both = snap(siteone={"status": "done"}, librecrawl={"status": "error"})
        self.assertEqual(by_key(both)["links"]["state"], "done")

    def test_a_part_whose_engines_all_failed_is_not_done(self):
        self.assertEqual(by_key(snap(geo={"status": "error"}))["access"]["state"], "failed")

    def test_the_report_starts_when_every_engine_has_finished(self):
        self.assertEqual(by_key(snap())["report"]["state"], "waiting")
        self.assertEqual(by_key(snap(finished=True))["report"]["state"], "running")

    def test_an_older_audit_service_without_live_numbers_still_gives_states(self):
        job = snap(geo={"status": "done"})
        del job["live"]
        parts = by_key(job)
        self.assertEqual((parts["access"]["state"], parts["pages"]["state"]), ("done", "running"))

    def test_an_engine_that_was_not_selected_is_left_out(self):
        self.assertNotIn("speed", by_key(snap(engines=["codoseo", "prompts"])))


# The test settings switch the cache off; the live states need a real one.
@override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "live-jobs"}}
)
class ProgressEndpointTests(TestCase):
    def setUp(self):
        cache.clear()
        self.org = Organization.objects.create(name="Acme", owner_email=OWNER, url="https://acme.com")
        BrandProfile.objects.create(
            organization=self.org,
            status=BrandProfile.Status.APPROVED,
            competitors=[{"name": "Rival", "url": "https://rival.com"}],
        )
        self.run_row = AnalysisRun.objects.create(
            url="https://acme.com",
            organization=self.org,
            email=OWNER,
            status=AnalysisRun.Status.ANALYZING,
            onboarding_prompts=["best tool?", 7, "cheapest tool?"],
        )

    def get(self, **params):
        return self.client.get(reverse("analyzer:run-progress"), {"email": OWNER, **params}).json()

    def test_the_workers_poll_reaches_the_screen(self):
        _on_progress(self.run_row.pk)(snap())
        body = self.get()
        self.assertEqual(body["progress"], 40)
        self.assertEqual(next(j for j in body["jobs"] if j["key"] == "answers")["done"], 12)

    def test_a_finished_run_reports_no_jobs(self):
        live_jobs.save(self.run_row.pk, snap())
        AnalysisRun.objects.filter(pk=self.run_row.pk).update(status=AnalysisRun.Status.COMPLETE)
        self.assertEqual(self.get()["jobs"], [])

    def test_a_cache_failure_does_not_stop_the_run(self):
        with patch.object(live_jobs.cache, "set", side_effect=ConnectionError):
            _on_progress(self.run_row.pk)(snap())
        self.run_row.refresh_from_db()
        self.assertEqual(self.run_row.progress, 40)

    def test_setup_is_for_the_signed_in_owner_only(self):
        self.assertNotIn("setup", self.get(setup="1"))
        with as_verified(OWNER):
            setup = self.get(setup="1")["setup"]
            self.assertNotIn("setup", self.get())
        self.assertEqual(setup["prompts"], ["best tool?", "cheapest tool?"])
        self.assertEqual(setup["competitors"], [{"name": "Rival", "domain": "rival.com"}])

    def test_a_signed_in_stranger_never_gets_someone_elses_setup(self):
        with as_verified("stranger@other.com"):
            self.assertEqual(self.get(setup="1"), {"found": False})
