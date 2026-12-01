"""The job coordinator: what runs next, exactly once, and never stuck."""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.analyzer.models import AnalysisRun, PipelineJob
from apps.analyzer.services.pipeline import coordinator as co

S = PipelineJob.Status
ENGINES = ["gpt", "claude", "deepseek"]


class CoordinatorTests(TestCase):
    def setUp(self):
        self.run = AnalysisRun.objects.create(url="https://acme.com", email="o@acme.com")
        co.create_jobs(self.run, ENGINES)
        self.sent: list[tuple[str, str]] = []

    def enqueue(self, job):
        self.sent.append((job.kind, job.key))

    def job(self, kind, key=""):
        return PipelineJob.objects.get(analysis_run=self.run, kind=kind, key=key)

    def run_job(self, kind, key="", status=S.DONE):
        """What a worker does: start the job, then report how it went."""
        job = self.job(kind, key)
        self.assertTrue(co.start_job(job.pk))
        return co.finish_job(job.pk, status, self.enqueue)

    def test_only_the_crawl_starts_first(self):
        co.advance(self.run.pk, self.enqueue)
        self.assertEqual(self.sent, [("crawl", "")])

    def test_after_the_crawl_its_dependents_start_together(self):
        co.advance(self.run.pk, self.enqueue)
        self.run_job("crawl")
        self.assertEqual(set(self.sent[1:]), {("prompts", ""), ("competitors", ""), ("site_checks", "")})

    def test_score_waits_for_every_engine_and_is_queued_once(self):
        co.advance(self.run.pk, self.enqueue)
        self.run_job("crawl")
        self.run_job("prompts")
        self.assertEqual({k for k, _ in self.sent}.intersection({"engine"}), {"engine"})
        self.run_job("engine", "gpt")
        self.run_job("engine", "claude")
        self.assertNotIn(("score", ""), self.sent)  # deepseek still running
        self.run_job("engine", "deepseek")
        self.assertEqual(self.sent.count(("score", "")), 1)

    def test_a_failed_engine_does_not_block_the_score(self):
        co.advance(self.run.pk, self.enqueue)
        self.run_job("crawl")
        self.run_job("prompts")
        self.run_job("engine", "gpt")
        self.run_job("engine", "claude")
        self.run_job("engine", "deepseek", status=S.FAILED)
        self.assertIn(("score", ""), self.sent)

    def test_a_failed_crawl_skips_what_needs_it_and_nothing_hangs(self):
        co.advance(self.run.pk, self.enqueue)
        self.run_job("crawl", status=S.FAILED)
        statuses = dict(PipelineJob.objects.filter(analysis_run=self.run).values_list("kind", "status"))
        self.assertEqual(statuses["prompts"], S.SKIPPED)
        self.assertEqual(statuses["engine"], S.SKIPPED)
        self.assertEqual(statuses["site_findings"], S.SKIPPED)
        # The score still runs (on whatever exists: it records "not enough data", never 0).
        self.assertEqual(statuses["score"], S.QUEUED)
        # Nothing is left waiting on something that can never finish.
        self.assertEqual(co.decide(co._statuses(self.run.pk)), ([], []))

    def test_advancing_twice_never_queues_twice(self):
        co.advance(self.run.pk, self.enqueue)
        co.advance(self.run.pk, self.enqueue)
        self.assertEqual(self.sent, [("crawl", "")])

    def test_a_redelivered_finished_job_does_not_run_again(self):
        co.advance(self.run.pk, self.enqueue)
        self.run_job("crawl")
        self.assertFalse(co.start_job(self.job("crawl").pk))

    def test_create_jobs_twice_is_safe(self):
        co.create_jobs(self.run, ENGINES)
        self.assertEqual(PipelineJob.objects.filter(analysis_run=self.run, kind="crawl").count(), 1)


class WatchdogTests(TestCase):
    def setUp(self):
        self.run = AnalysisRun.objects.create(url="https://acme.com", email="o@acme.com")
        co.create_jobs(self.run, ["gpt"])
        self.sent = []
        co.advance(self.run.pk, lambda j: self.sent.append(j.kind))
        self.crawl = PipelineJob.objects.get(analysis_run=self.run, kind="crawl")

    def test_stuck_job_is_requeued_once_then_given_up(self):
        later = timezone.now() + timedelta(minutes=10)
        self.assertEqual(co.watchdog(lambda j: self.sent.append(j.kind), now=later), 1)
        self.crawl.refresh_from_db()
        self.assertEqual((self.crawl.status, self.crawl.attempts), (S.QUEUED, 2))
        even_later = later + timedelta(minutes=10)
        co.watchdog(lambda j: self.sent.append(j.kind), now=even_later)
        self.crawl.refresh_from_db()
        self.assertEqual(self.crawl.status, S.TIMED_OUT)
        # giving up on a required job skips its dependents instead of leaving them waiting
        self.assertEqual(PipelineJob.objects.get(analysis_run=self.run, kind="prompts").status, S.SKIPPED)

    def test_a_job_within_its_limit_is_left_alone(self):
        self.assertEqual(co.watchdog(lambda j: None, now=timezone.now() + timedelta(seconds=30)), 0)


class DecideTests(TestCase):
    def test_pure_rules(self):
        jobs = {("crawl", ""): S.DONE, ("prompts", ""): S.PENDING, ("engine", "gpt"): S.PENDING}
        to_queue, to_skip = co.decide(jobs)
        self.assertEqual((to_queue, to_skip), ([("prompts", "")], []))
