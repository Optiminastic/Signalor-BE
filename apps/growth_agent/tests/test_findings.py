"""
Findings -> Calendar to-dos: detectors, the sync (open, update, auto-close, dismiss), and the flow.

Run: python manage.py test apps.growth_agent.tests.test_findings --settings=config.settings.test
"""

from datetime import timedelta
from unittest import mock

from django.test import SimpleTestCase, override_settings
from django.utils import timezone

from ..models import AgentActionLog, GrowthCycle, GrowthProgram, GrowthTask
from ..services.execution import task_flow
from ..services.findings import collect, detect
from ..services.findings.sync import FIXED, FOUND, sync
from ..services.planning import plan as planning
from ..services.site_watch import checks
from .test_api import PRO_EMAIL, GrowthApiTestCase

SITE = "https://pro.example"
UP = {"url": SITE, "down": False, "noindex": False, "blocked": [], "sitemap_missing": False}


class DetectorTests(SimpleTestCase):
    def test_a_healthy_site_has_no_findings(self):
        self.assertEqual(detect.site_findings(UP), [])

    def test_site_problems_each_become_one_finding(self):
        state = {**UP, "noindex": True, "blocked": ["GPTBot", "ClaudeBot"], "sitemap_missing": True}
        found = {f.kind: f for f in detect.site_findings(state)}
        self.assertEqual(set(found), {detect.HOMEPAGE_NOINDEX, detect.BOTS_BLOCKED, detect.SITEMAP_MISSING})
        self.assertEqual(found[detect.BOTS_BLOCKED].items, ("GPTBot", "ClaudeBot"))
        self.assertIn("2 crawlers", found[detect.BOTS_BLOCKED].title)
        self.assertTrue(found[detect.HOMEPAGE_NOINDEX].urgent)

    def test_a_down_site_reports_only_that(self):
        found = detect.site_findings({"url": SITE, "down": True, "status": 503})
        self.assertEqual([f.kind for f in found], [detect.SITE_DOWN])
        self.assertIn("503", found[0].why)

    def test_new_pages_missing_from_the_sitemap_are_one_finding(self):
        sitemap = [f"{SITE}/", f"{SITE}/pricing/", "https://www.pro.example/blog"]
        known = [
            f"{SITE}/pricing",  # listed (trailing slash differs)
            f"{SITE}/blog#top",  # listed (www and fragment differ)
            f"{SITE}/new-feature?utm=x",  # missing
            f"{SITE}/guides/geo/",  # missing
            f"{SITE}/logo.png",  # not a page
            f"{SITE}/wp-admin/edit",  # not a page
            f"{SITE}/sign-in",  # an auth page: never belongs in a sitemap
            "https://other.example/page",  # another site
            "mailto:hi@pro.example",
        ]
        (finding,) = detect.sitemap_findings(SITE, sitemap, known)
        self.assertEqual(finding.items, (f"{SITE}/guides/geo", f"{SITE}/new-feature"))
        self.assertEqual(finding.title, "Add 2 pages to your sitemap")
        self.assertEqual(detect.sitemap_findings(SITE, sitemap, [f"{SITE}/pricing"]), [])

    def test_only_links_that_really_are_pages_are_reported(self):
        known = [f"{SITE}/real", f"{SITE}/redirects", f"{SITE}/gone"]
        (finding,) = detect.sitemap_findings(SITE, [f"{SITE}/"], known, lambda url: url.endswith("/real"))
        self.assertEqual(finding.items, (f"{SITE}/real",))
        self.assertEqual(detect.sitemap_findings(SITE, [f"{SITE}/"], known, lambda _url: False), [])

    def test_indexing_report_findings(self):
        report = {"to_request": [{"url": f"{SITE}/a"}], "dropped": [f"{SITE}/b", f"{SITE}/c"]}
        found = {f.kind: f for f in detect.indexing_findings(report)}
        self.assertEqual(
            found[detect.REQUEST_INDEXING].title, "Request indexing for 1 page in Search Console"
        )
        self.assertEqual(found[detect.PAGES_DROPPED].items, (f"{SITE}/b", f"{SITE}/c"))
        self.assertEqual(detect.indexing_findings({"to_request": [], "dropped": []}), [])

    def test_waiting_tasks_ask_for_the_tool_that_blocks_most(self):
        (finding,) = detect.setup_findings({"Connect Gmail": 1, "Connect WordPress": 4})
        self.assertEqual(finding.title, "Connect WordPress")
        self.assertIn("5 planned tasks", finding.why)

    def test_the_homepage_reader_collects_links(self):
        page = checks.read_homepage('<a href="/new">x</a><a href="https://pro.example/blog">y</a>')
        self.assertEqual(page["links"], ["/new", "https://pro.example/blog"])


class SyncTestCase(GrowthApiTestCase):
    def setUp(self):
        super().setUp()
        self.today = timezone.now().date()
        self.program = GrowthProgram.objects.create(
            organization=self.pro_org, created_by_email=PRO_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        self.cycle = GrowthCycle.objects.create(
            program=self.program,
            starts_on=self.today - timedelta(days=3),
            ends_on=self.today + timedelta(days=24),
        )

    def missing(self, *pages):
        return detect.sitemap_findings(SITE, [f"{SITE}/"], [f"{SITE}/{p}" for p in pages])

    def todos(self, **filters):
        return GrowthTask.objects.filter(channel="owner_todo", **filters)


class SyncTests(SyncTestCase):
    def test_a_finding_opens_one_to_do_however_often_it_is_synced(self):
        for _ in range(3):
            sync(self.program, detect.SITEMAP_KINDS, self.missing("new-page"))
        task = self.todos().get()
        self.assertEqual((task.tactic, task.status), (detect.NOT_IN_SITEMAP, GrowthTask.Status.PLANNED))
        self.assertEqual(task.result_payload["finding"]["items"], [f"{SITE}/new-page"])
        self.assertLess(task.scheduled_for.weekday(), 5)
        self.assertEqual(AgentActionLog.objects.filter(action=FOUND).count(), 1)

    def test_the_to_do_follows_the_finding_as_pages_change(self):
        sync(self.program, detect.SITEMAP_KINDS, self.missing("a"))
        result = sync(self.program, detect.SITEMAP_KINDS, self.missing("a", "b", "c"))
        self.assertEqual((result.opened, result.updated), (0, 1))
        self.assertEqual(self.todos().get().title, "Add 3 pages to your sitemap")

    def test_it_closes_by_itself_when_the_problem_is_gone(self):
        sync(self.program, detect.SITEMAP_KINDS, self.missing("a"))
        result = sync(self.program, detect.SITEMAP_KINDS, [])
        task = self.todos().get()
        self.assertEqual((result.fixed, task.status), (1, GrowthTask.Status.DONE))
        self.assertEqual(task.result_payload["verified_fixed_on"], self.today.isoformat())
        self.assertTrue(AgentActionLog.objects.filter(action=FIXED, task=task).exists())

    def test_a_problem_that_comes_back_opens_a_new_to_do(self):
        sync(self.program, detect.SITEMAP_KINDS, self.missing("a"))
        sync(self.program, detect.SITEMAP_KINDS, [])
        sync(self.program, detect.SITEMAP_KINDS, self.missing("a"))
        self.assertEqual(self.todos(status=GrowthTask.Status.PLANNED).count(), 1)
        self.assertEqual(self.todos().count(), 2)

    def test_what_could_not_be_checked_is_never_closed(self):
        sync(self.program, detect.SITEMAP_KINDS, self.missing("a"))
        sync(self.program, detect.SITE_KINDS, [])  # the sitemap was not evaluated this time
        self.assertEqual(self.todos().get().status, GrowthTask.Status.PLANNED)

    def test_a_dismissed_finding_stays_quiet_for_two_weeks(self):
        sync(self.program, detect.SITEMAP_KINDS, self.missing("a"))
        task = self.todos().get()
        planning.set_task_status(self.cycle, task.id, GrowthTask.Status.SKIPPED)
        self.assertEqual(sync(self.program, detect.SITEMAP_KINDS, self.missing("a")).opened, 0)
        GrowthTask.objects.filter(pk=task.pk).update(updated_at=timezone.now() - timedelta(days=15))
        self.assertEqual(sync(self.program, detect.SITEMAP_KINDS, self.missing("a")).opened, 1)

    def test_no_open_plan_means_nothing_is_created(self):
        GrowthCycle.objects.update(status=GrowthCycle.Status.COMPLETED)
        self.assertEqual(sync(self.program, detect.SITEMAP_KINDS, self.missing("a")).opened, 0)


@override_settings(GROWTH_FINDINGS_ENABLED=True)
class CollectTests(SyncTestCase):
    FETCH = "apps.growth_agent.services.findings.collect.fetch_entries"

    def test_the_site_check_raises_pages_missing_from_the_sitemap(self):
        entry = mock.Mock(url=f"{SITE}/")
        live = mock.patch(
            "apps.growth_agent.services.findings.collect._live_checker", return_value=lambda _u: True
        )
        with mock.patch(self.FETCH, return_value=[entry]), live:
            collect.after_site_check(self.program, UP, ["/new-page", "/"])
        self.assertEqual(self.todos().get().tactic, detect.NOT_IN_SITEMAP)

    def test_an_unreadable_sitemap_is_unknown_not_fixed(self):
        sync(self.program, detect.SITEMAP_KINDS, self.missing("a"))
        with mock.patch(self.FETCH, return_value=[]):
            collect.after_site_check(self.program, UP, [])
        self.assertEqual(self.todos().get().status, GrowthTask.Status.PLANNED)

    def test_a_down_site_does_not_close_the_other_to_dos(self):
        sync(self.program, detect.SITE_KINDS, detect.site_findings({**UP, "noindex": True}))
        collect.after_site_check(self.program, {"url": SITE, "down": True, "status": 500}, [])
        kinds = set(self.todos(status=GrowthTask.Status.PLANNED).values_list("tactic", flat=True))
        self.assertEqual(kinds, {detect.HOMEPAGE_NOINDEX, detect.SITE_DOWN})

    def test_tasks_waiting_on_a_tool_raise_one_connect_to_do(self):
        for i in range(2):
            GrowthTask.objects.create(
                cycle=self.cycle,
                week=1,
                scheduled_for=self.today,
                channel="owned_content",
                tactic="answer_content",
                title=f"t{i}",
                result_payload={"waiting_for": "Connect WordPress"},
            )
        collect.from_stored(self.program)
        task = self.todos().get()
        self.assertEqual((task.tactic, task.title), (detect.CONNECT_TOOL, "Connect WordPress"))

    def test_a_failure_never_reaches_the_caller(self):
        with mock.patch("apps.growth_agent.services.findings.collect._site", side_effect=RuntimeError("x")):
            self.assertIsNone(collect.after_site_check(self.program, UP, []))


class SwitchedOffTests(SyncTestCase):
    def test_findings_do_nothing_until_switched_on(self):
        with override_settings(GROWTH_FINDINGS_ENABLED=False):
            self.assertIsNone(collect.after_site_check(self.program, {**UP, "noindex": True}, []))
            collect.from_stored(self.program)
        self.assertFalse(self.todos().exists())


class OwnerToDoTests(SyncTestCase):
    def test_the_owner_can_mark_their_own_to_do_done_but_not_an_agent_task(self):
        sync(self.program, detect.SITEMAP_KINDS, self.missing("a"))
        todo = self.todos().get()
        self.assertIsNotNone(planning.set_task_status(self.cycle, todo.id, GrowthTask.Status.DONE))
        agent_task = GrowthTask.objects.create(
            cycle=self.cycle,
            week=1,
            scheduled_for=self.today,
            channel="outreach_email",
            tactic="listicle_inclusion",
            title="x",
        )
        self.assertIsNone(planning.set_task_status(self.cycle, agent_task.id, GrowthTask.Status.DONE))

    def test_no_channel_ever_tries_to_run_an_owner_to_do(self):
        from ..services.execution.executor import due_tasks

        sync(self.program, detect.SITEMAP_KINDS, self.missing("a"))
        self.assertFalse(due_tasks(self.today + timedelta(days=30)).filter(channel="owner_todo").exists())

    def test_its_flow_is_found_your_fix_verified(self):
        pos = task_flow.position(
            "planned", "", {"finding": {"how": "Add them."}}, channel="owner_todo", queued=False
        )
        self.assertEqual((pos.stage, pos.step, pos.note), ("review", "owner_fix", "Add them."))
        labels = [s["label"] for s in task_flow.stages_for(pos, "owner_todo")]
        self.assertEqual(labels, ["Found by the agent", "Your fix", "Verified fixed"])
        done = task_flow.position(
            "done", "", {"verified_fixed_on": "2026-12-14"}, channel="owner_todo", queued=False
        )
        self.assertIn("2026-12-14", done.note)
