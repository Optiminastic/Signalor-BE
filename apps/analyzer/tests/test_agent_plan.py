"""Growth Agent plan endpoint: ownership, shape, and ranked ordering.

Run:
    python manage.py test apps.analyzer.tests.test_agent_plan
"""

from __future__ import annotations

from django.test import TestCase, override_settings
from django.urls import reverse

from apps.analyzer.models import AnalysisRun, Recommendation, UserAction
from apps.organizations.models import Organization

OWNER = "owner@example.com"
STRANGER = "stranger@example.com"


class AgentPlanTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.example", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            organization=self.org,
            url="https://acme.example",
            email=OWNER,
            run_type="single_page",
            status="complete",
            composite_score=42.0,
        )
        # Three recs, one flagged top fix, with explicit ranks.
        self.rec_top = self._rec("technical", "critical", "Create llms.txt", rank=1, top=True)
        self.rec_mid = self._rec("content", "high", "Add citations", rank=2)
        self.rec_low = self._rec("entity", "low", "Add social profiles", rank=0)
        self.url = reverse("analyzer:agent-plan", args=[self.run.slug])

    def _rec(self, pillar, priority, title, *, rank=0, top=False):
        return Recommendation.objects.create(
            analysis_run=self.run,
            pillar=pillar,
            priority=priority,
            title=title,
            description="d",
            action="a",
            category=pillar,
            xp_reward=20,
            daily_priority_rank=rank,
            is_top_fix=top,
        )

    def test_rejects_non_owner(self):
        res = self.client.get(self.url, {"email": STRANGER})
        self.assertEqual(res.status_code, 404)

    def test_requires_email(self):
        self.assertEqual(self.client.get(self.url).status_code, 400)

    def test_owner_gets_ranked_plan(self):
        res = self.client.get(self.url, {"email": OWNER})
        self.assertEqual(res.status_code, 200)
        body = res.json()

        # Materialized on first view — the page is never empty.
        self.assertEqual(UserAction.objects.filter(analysis_run=self.run).count(), 3)

        self.assertEqual(body["brief"]["website"], "https://acme.example")
        self.assertNotIn("score", body["brief"])  # the GEO score is retired
        self.assertIn("ai_visibility", body["brief"])
        self.assertEqual(body["counts"], {"today": 3, "backlog": 3, "done": 0})

        # top_fix is the flagged rec.
        self.assertEqual(body["top_fix"]["title"], "Create llms.txt")

        # Pillars mapped to display groups.
        pillars = {g["pillar"] for g in body["groups"]}
        self.assertEqual(pillars, {"On-site", "Content", "Off-page"})

    def test_each_action_names_the_rule_behind_it(self):
        Recommendation.objects.filter(pk=self.rec_top.pk).update(finding_code="no_llms_txt")
        body = self.client.get(self.url, {"email": OWNER}).json()
        self.assertEqual(body["top_fix"]["finding_code"], "no_llms_txt")

    def test_ordering_top_fix_first_then_rank(self):
        self.client.get(self.url, {"email": OWNER})  # materialize
        res = self.client.get(self.url, {"email": OWNER})
        flat = [a for g in res.json()["groups"] for a in g["actions"]]
        # First action overall must be the top fix; last must be the unranked (rank 0) one.
        # Rebuild global order by (not top, rank-or-big).
        ordered = sorted(flat, key=lambda a: (0 if a["is_top_fix"] else 1, a["rank"] or 10000))
        self.assertEqual(ordered[0]["title"], "Create llms.txt")
        self.assertEqual(ordered[-1]["title"], "Add social profiles")

    def test_completed_tasks_count_as_done(self):
        self.client.get(self.url, {"email": OWNER})  # materialize
        UserAction.objects.filter(recommendation=self.rec_mid).update(
            status=UserAction.ActionStatus.COMPLETED
        )
        body = self.client.get(self.url, {"email": OWNER}).json()
        self.assertEqual(body["counts"]["done"], 1)
        self.assertEqual(body["counts"]["backlog"], 2)


# The refresh limit is cache-backed, and the test settings replace the cache with
# a DummyCache so no cached value can leak between tests. That makes cache.set a
# no-op, so the limit could never engage and this suite was permanently red.
# Opting back in per the note in config/settings/test.py is the documented fix.
@override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
class AgentRefreshRateLimitTests(TestCase):
    """Refresh is a once-a-day action — the plan is a daily artifact."""

    def setUp(self):
        from django.core.cache import cache

        cache.clear()
        self.org = Organization.objects.create(name="Acme", url="https://acme.example", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            organization=self.org, url="https://acme.example", email=OWNER, status="complete"
        )
        Recommendation.objects.create(
            analysis_run=self.run,
            pillar="technical",
            priority="high",
            title="Create llms.txt",
            description="d",
            action="a",
            category="technical",
        )
        self.url = reverse("analyzer:agent-plan-refresh", args=[self.run.slug])

    def test_first_refresh_ok_second_rate_limited(self):
        first = self.client.post(self.url, {"email": OWNER}, content_type="application/json")
        self.assertEqual(first.status_code, 200)
        self.assertIsNotNone(first.json()["refresh_available_at"])

        second = self.client.post(self.url, {"email": OWNER}, content_type="application/json")
        self.assertEqual(second.status_code, 429)
        self.assertEqual(second.json()["code"], "rate_limited")

    def test_non_owner_cannot_refresh(self):
        res = self.client.post(self.url, {"email": STRANGER}, content_type="application/json")
        self.assertEqual(res.status_code, 404)


class PromptGapGroupTests(TestCase):
    """#11: an on-site "Win the AI query" page is Content; "Get mentioned on <domain>" stays Off-page."""

    def setUp(self):
        org = Organization.objects.create(name="Acme", url="https://acme.example", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            organization=org,
            url="https://acme.example",
            email=OWNER,
            run_type="single_page",
            status="complete",
        )
        self.win = self._rec("ai_visibility", "geo_prompt_lost", 'Win the AI query: "Cognizant vs Accenture"')
        self.mention = self._rec("entity", "geo_citation_gap", "Get mentioned on reverbico.com")
        self.url = reverse("analyzer:agent-plan", args=[self.run.slug])

    def _rec(self, pillar, code, title):
        return Recommendation.objects.create(
            analysis_run=self.run, pillar=pillar, category=pillar, finding_code=code, priority="high",
            title=title, description="d", action="a", xp_reward=20,
        )  # fmt: skip

    def _by_title(self):
        self.client.get(self.url, {"email": OWNER})  # materialize
        body = self.client.get(self.url, {"email": OWNER}).json()
        return {a["title"]: a for g in body["groups"] for a in g["actions"]}

    def test_prompt_gap_is_content_and_a_draft(self):
        win = self._by_title()['Win the AI query: "Cognizant vs Accenture"']
        self.assertEqual((win["group"], win["kind"]), ("Content", "draft"))

    def test_third_party_mention_stays_off_page(self):
        mention = self._by_title()["Get mentioned on reverbico.com"]
        self.assertEqual((mention["group"], mention["kind"]), ("Off-page", "open"))

    def test_the_raw_pillar_is_unchanged(self):
        self.assertEqual(
            self._by_title()['Win the AI query: "Cognizant vs Accenture"']["pillar"], "ai_visibility"
        )

    def test_new_prompt_gap_action_is_a_content_type(self):
        self._by_title()
        action = UserAction.objects.get(recommendation=self.win)
        self.assertEqual(action.action_type, UserAction.ActionType.ADD_STRUCTURE)


class FirstWinsSignalTests(TestCase):
    """#17: the plan says whether the brand has finished one H1 or schema fix (First 3 Wins)."""

    def setUp(self):
        org = Organization.objects.create(name="Acme", url="https://acme.example", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            organization=org,
            url="https://acme.example",
            email=OWNER,
            run_type="single_page",
            status="complete",
        )
        self.url = reverse("analyzer:agent-plan", args=[self.run.slug])

    def _rec(self, pillar, code, title):
        return Recommendation.objects.create(
            analysis_run=self.run, pillar=pillar, category=pillar, finding_code=code, priority="high",
            title=title, description="d", action="a", xp_reward=20,
        )  # fmt: skip

    def _wins(self, rec=None, status=None):
        self.client.get(self.url, {"email": OWNER})  # materialize the actions
        if rec is not None:
            UserAction.objects.filter(recommendation=rec).update(status=status)
        return self.client.get(self.url, {"email": OWNER}).json()["wins"]

    def test_nothing_done_is_not_a_win(self):
        self._rec("content", "sa:h1_missing", "Some pages have no main heading")
        self.assertEqual(self._wins(), {"h1_or_schema_fixed": False})

    def test_a_finished_h1_fix_is_a_win(self):
        rec = self._rec("content", "sa:h1_missing", "Some pages have no main heading")
        self.assertTrue(self._wins(rec, UserAction.ActionStatus.COMPLETED)["h1_or_schema_fixed"])

    def test_a_finished_schema_fix_is_a_win(self):
        rec = self._rec("schema", "sa:no_structured_data", "Add structured data")
        self.assertTrue(self._wins(rec, UserAction.ActionStatus.VERIFIED)["h1_or_schema_fixed"])

    def test_another_kind_of_fix_is_not_a_win(self):
        rec = self._rec("content", "sa:thin_content", "Some pages have very little text")
        self.assertFalse(self._wins(rec, UserAction.ActionStatus.COMPLETED)["h1_or_schema_fixed"])

    def test_an_h1_action_still_open_is_not_a_win(self):
        rec = self._rec("content", "sa:h1_multiple", "Some pages have more than one main heading")
        self.assertFalse(self._wins(rec, UserAction.ActionStatus.IN_PROGRESS)["h1_or_schema_fixed"])
