"""Jobs mode (pipeline plan step 2c): complete at the score, Actions in the background."""

from unittest import mock

from bs4 import BeautifulSoup
from django.test import TestCase, override_settings

from apps.analyzer.models import AnalysisRun, PipelineJob
from apps.analyzer.pipeline.crawler import CrawlResult
from apps.analyzer.services.pipeline import handoff, jobs
from apps.organizations.models import Organization

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


def crawl(url, html="<html><title>Acme</title><body>Hello world</body></html>"):
    return CrawlResult(
        url=url, status_code=200, html=html, soup=BeautifulSoup(html, "html.parser"), text="Hello world"
    )


def ctx(run_url="https://acme.com"):
    return handoff.ActionsContext(
        crawl=crawl(run_url),
        additional_crawls=[crawl(f"{run_url}/about")],
        content_details={"findings": []},
        schema_details={},
        eeat_details={},
        technical_details={},
        pillar_scores={"content": 60.0, "schema": 40.0, "eeat": 30.0, "technical": 70.0},
        page_scores_data=[],
        siteone_report=None,
        industry="ecommerce",
    )


@override_settings(CACHES=LOCMEM)
class HandoffTests(TestCase):
    def test_round_trip_rebuilds_the_pages(self):
        handoff.save(7, ctx())
        loaded = handoff.load(7)
        self.assertEqual(loaded.crawl.soup.title.get_text(), "Acme")
        self.assertEqual(loaded.additional_crawls[0].url, "https://acme.com/about")
        self.assertEqual(loaded.pillar_scores["technical"], 70.0)
        handoff.clear(7)
        self.assertIsNone(handoff.load(7))


@override_settings(CACHES=LOCMEM, PIPELINE_JOBS_ENABLED=True)
class JobsModeTests(TestCase):
    def setUp(self):
        org = Organization.objects.create(name="Acme", url="https://acme.com", owner_email="o@acme.com")
        self.run = AnalysisRun.objects.create(url="https://acme.com", email="o@acme.com", organization=org)
        self.sent = []

    def hand_off(self):
        with mock.patch.object(jobs, "enqueue", side_effect=lambda job: self.sent.append(job.pk)):
            jobs.hand_off_to_actions_job(self.run, ctx())

    def test_the_run_is_complete_at_the_score_and_actions_are_queued(self):
        with mock.patch("apps.integrations.services.slack.notify.notify_analysis_complete") as slack:
            self.hand_off()
        self.run.refresh_from_db()
        self.assertEqual(self.run.status, AnalysisRun.Status.COMPLETE)
        self.assertIsNone(self.run.actions_ready_at)
        slack.assert_not_called()  # notifications wait for the Actions
        job = PipelineJob.objects.get(analysis_run=self.run, kind="actions")
        self.assertEqual((job.status, self.sent), (PipelineJob.Status.QUEUED, [job.pk]))

    def test_the_actions_job_runs_then_releases_the_notifications(self):
        self.hand_off()
        job = PipelineJob.objects.get(analysis_run=self.run, kind="actions")
        with (
            mock.patch("apps.analyzer.tasks.analysis._run_actions_phase") as actions,
            mock.patch("apps.integrations.services.slack.notify.notify_analysis_complete") as slack,
        ):
            jobs.run_pipeline_job(job.pk)
        actions.assert_called_once()
        self.run.refresh_from_db()
        self.assertIsNotNone(self.run.actions_ready_at)
        slack.assert_called()
        job.refresh_from_db()
        self.assertEqual(job.status, PipelineJob.Status.DONE)
        self.assertIsNone(handoff.load(self.run.id))  # cleaned up

    def test_a_redelivered_actions_job_does_not_run_twice(self):
        self.hand_off()
        job = PipelineJob.objects.get(analysis_run=self.run, kind="actions")
        with mock.patch("apps.analyzer.tasks.analysis._run_actions_phase") as actions:
            jobs.run_pipeline_job(job.pk)
            jobs.run_pipeline_job(job.pk)
        actions.assert_called_once()

    def test_an_expired_handoff_fails_the_job_and_keeps_the_score(self):
        self.hand_off()
        handoff.clear(self.run.id)
        job = PipelineJob.objects.get(analysis_run=self.run, kind="actions")
        jobs.run_pipeline_job(job.pk)
        job.refresh_from_db()
        self.run.refresh_from_db()
        self.assertEqual(job.status, PipelineJob.Status.FAILED)
        self.assertIn("expired", job.error)
        self.assertEqual(self.run.status, AnalysisRun.Status.COMPLETE)  # the score stays shown
        self.assertIsNone(self.run.actions_ready_at)


class FlagTests(TestCase):
    def test_jobs_mode_is_off_by_default(self):
        self.assertFalse(jobs.pipeline_jobs_enabled())
