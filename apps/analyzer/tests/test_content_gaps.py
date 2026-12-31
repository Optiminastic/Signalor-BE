"""Content gaps: which prompts count as uncovered, topic grouping, access, and drafting a gap.

Run: python manage.py test apps.analyzer.tests.test_content_gaps --settings=config.settings.test
"""

from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, ContentDraft, ContentGap, PromptResult, PromptTrack
from apps.analyzer.services import content_drafts, content_gaps
from apps.analyzer.services.content_gaps import Topic, TopicPlan
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"
GAPS = "apps.analyzer.services.content_gaps"


class GapFixture(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete"
        )
        self.client = APIClient()
        self.base = f"/api/analyzer/runs/s/{self.run.slug}/content/gaps/"

    def track(self, text, *, mentioned=None, days_ago=1, deleted=False):
        t = PromptTrack.objects.create(
            analysis_run=self.run, prompt_text=text, deleted_at=timezone.now() if deleted else None
        )
        for named in mentioned or []:
            r = PromptResult.objects.create(prompt_track=t, engine="chatgpt", brand_mentioned=named)
            PromptResult.objects.filter(pk=r.pk).update(checked_at=timezone.now() - timedelta(days=days_ago))
        return t


class UncoveredTests(GapFixture):
    def test_prompts_the_brand_is_left_out_of_come_worst_covered_first(self):
        never = self.track("boutique hotels near BKC", mentioned=[False, False])
        partly = self.track("hotels in Bandra", mentioned=[False, True, True])  # named 2 of 3
        self.track("always named", mentioned=[True, True])  # covered everywhere
        self.track("not checked yet")  # no answers: unknown, not a gap
        self.track("old answers only", mentioned=[False], days_ago=60)  # stale
        self.track("removed prompt", mentioned=[False], deleted=True)
        self.assertEqual([p["id"] for p in content_gaps.uncovered_prompts(self.run)], [never.id, partly.id])

    def test_a_brand_named_everywhere_still_gets_its_tracked_prompts(self):
        a = self.track("best brokers in India", mentioned=[True, True])
        b = self.track("zero brokerage apps")
        result = [
            {"topic": "Brokers", "prompts": [{"id": a.id, "text": a.prompt_text, "volume": a.search_volume}]},
            {
                "topic": "Other questions",
                "prompts": [{"id": b.id, "text": b.prompt_text, "volume": b.search_volume}],
            },
        ]
        with mock.patch(f"{GAPS}.group_into_topics", return_value=result) as group:
            gaps = content_gaps.refresh_gaps(self.run)
        self.assertEqual({p["id"] for p in group.call_args.args[0]}, {a.id, b.id})
        self.assertEqual([g.topic for g in gaps], ["Brokers", "Other questions"])


class GroupingTests(GapFixture):
    def test_every_prompt_lands_in_one_topic_and_bad_indexes_are_ignored(self):
        prompts = [{"id": i, "text": f"q{i}"} for i in range(4)]
        plan = TopicPlan(
            topics=[
                Topic(name="BKC stays", prompts=[0, 1, 1, 9]),
                Topic(name="Dining", prompts=[1, 2]),  # 1 already used
                Topic(name="Empty", prompts=[42]),
            ]
        )
        with mock.patch(f"{GAPS}.ask_structured", return_value=plan):
            groups = content_gaps.group_into_topics(prompts)
        self.assertEqual(
            [(g["topic"], [p["id"] for p in g["prompts"]]) for g in groups],
            [("BKC stays", [0, 1]), ("Dining", [2]), ("Other questions", [3])],
        )

    def test_grouping_unavailable_is_an_error(self):
        with (
            mock.patch(f"{GAPS}.ask_structured", return_value=None),
            self.assertRaises(content_gaps.GapError),
        ):
            content_gaps.group_into_topics([{"id": 1, "text": "q"}])


class GapApiTests(GapFixture):
    def refresh(self, email=OWNER, plan=None):
        with mock.patch(f"{GAPS}.ask_structured", return_value=plan) as ask:
            res = self.client.post(f"{self.base}refresh/", {"email": email}, format="json")
        return res, ask

    def test_refresh_builds_gaps_and_skips_handled_prompts(self):
        a = self.track("boutique hotels near BKC", mentioned=[False])
        b = self.track("best stays BKC business", mentioned=[False])
        handled = self.track("private dining Bandra", mentioned=[False])
        ContentGap.objects.create(
            organization=self.org,
            topic="Dining",
            prompts=[{"id": handled.id, "text": "x"}],
            status="dismissed",
        )
        res, ask = self.refresh(plan=TopicPlan(topics=[Topic(name="BKC stays", prompts=[0, 1])]))
        self.assertEqual(res.status_code, 200)
        self.assertNotIn("private dining", ask.call_args.args[0])
        gaps = res.json()["gaps"]
        self.assertEqual(len(gaps), 1)
        self.assertEqual(gaps[0]["topic"], "BKC stays")
        self.assertEqual(
            sorted(p["text"] for p in gaps[0]["prompts"]), sorted([a.prompt_text, b.prompt_text])
        )
        listed = self.client.get(self.base, {"email": OWNER}).json()["gaps"]
        self.assertEqual([g["topic"] for g in listed], ["BKC stays"])

    def test_refresh_replaces_open_gaps_but_keeps_handled_ones(self):
        ContentGap.objects.create(organization=self.org, topic="Old open", prompts=[])
        kept = ContentGap.objects.create(organization=self.org, topic="Done", prompts=[], status="drafted")
        res, ask = self.refresh()
        self.assertEqual(res.json()["gaps"], [])
        ask.assert_not_called()  # nothing uncovered, no LLM call
        self.assertEqual(list(ContentGap.objects.values_list("id", flat=True)), [kept.id])

    def test_stranger_cannot_list_refresh_dismiss_or_draft(self):
        gap = ContentGap.objects.create(organization=self.org, topic="BKC", prompts=[{"id": 1, "text": "q"}])
        self.assertEqual(self.client.get(self.base, {"email": STRANGER}).status_code, 404)
        res, ask = self.refresh(email=STRANGER)
        self.assertEqual(res.status_code, 404)
        ask.assert_not_called()
        for action in ("dismiss", "draft"):
            with (
                mock.patch(f"{GAPS}.ask_structured"),
                mock.patch.object(content_drafts, "start_generation") as start,
            ):
                r = self.client.post(f"{self.base}{gap.id}/{action}/", {"email": STRANGER}, format="json")
            self.assertEqual(r.status_code, 404)
            start.assert_not_called()
        gap.refresh_from_db()
        self.assertEqual(gap.status, "open")

    def test_dismiss_hides_the_gap(self):
        gap = ContentGap.objects.create(organization=self.org, topic="BKC", prompts=[])
        self.client.post(f"{self.base}{gap.id}/dismiss/", {"email": OWNER}, format="json")
        self.assertEqual(self.client.get(self.base, {"email": OWNER}).json()["gaps"], [])

    def test_drafting_a_gap_writes_one_page_for_its_prompts(self):
        gap = ContentGap.objects.create(
            organization=self.org,
            topic="Boutique hotels near BKC",
            prompts=[{"id": 1, "text": "boutique hotels near BKC"}, {"id": 2, "text": "BKC business stays"}],
        )
        url = f"{self.base}{gap.id}/draft/"
        with mock.patch.object(content_drafts, "start_generation") as start:
            first = self.client.post(url, {"email": OWNER}, format="json")
            again = self.client.post(url, {"email": OWNER}, format="json")
        self.assertEqual(first.status_code, 202)
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.json()["id"], first.json()["id"])
        start.assert_called_once()
        draft = ContentDraft.objects.get()
        self.assertEqual(
            [p["text"] for p in draft.prompts], ["boutique hotels near BKC", "BKC business stays"]
        )
        gap.refresh_from_db()
        self.assertEqual((gap.status, gap.draft_id), ("drafted", draft.id))


class DraftPromptTests(TestCase):
    def test_writer_topic_lists_the_prompts_to_answer(self):
        draft = ContentDraft(topic="BKC stays", prompts=["boutique hotels near BKC"])
        topic = content_drafts.writer_topic(draft)
        self.assertIn("BKC stays", topic)
        self.assertIn("- boutique hotels near BKC", topic)
        plain = content_drafts.writer_topic(ContentDraft(topic="Plain"))
        self.assertTrue(plain.startswith("Plain\n"))
        self.assertNotIn("QUESTIONS", plain)

    def test_prompts_answered_counts_valid_unique_indexes(self):
        result = content_drafts.Coverage(answered=[0, 0, 2, 7])
        with mock.patch("apps.analyzer.services.content_drafts.ask_structured", return_value=result):
            self.assertEqual(content_drafts.prompts_answered("# Page", ["a", "b", "c"]), 2)
        self.assertIsNone(content_drafts.prompts_answered("# Page", []))
