"""Articles on the Calendar: planning a day, the entries shown, and scheduling several at once.

Run: python manage.py test apps.analyzer.tests.test_article_calendar --settings=config.settings.test
"""

from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, ArticlePublication, ArticleTemplate, ContentDraft
from apps.analyzer.services import article_calendar, content_calendar
from apps.integrations.models import Integration
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"
START = "apps.analyzer.services.article_publishing.start"
GENERATE = "apps.analyzer.services.content_drafts.start_generation"
Pub = ArticlePublication


class Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra Oak", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete"
        )
        Integration.objects.create(
            organization=self.org,
            provider="wordpress",
            is_active=True,
            metadata={"site_url": "https://bandra.example", "username": "u"},
        )
        self.template = ArticleTemplate.objects.create(organization=self.org, name="Guide", settings={})
        self.client = APIClient()
        self.base = f"/api/analyzer/runs/s/{self.run.slug}/content/"
        self.today = timezone.localdate()

    def article(self, title="Oak care", **over) -> ContentDraft:
        fields = {
            "organization": self.org,
            "analysis_run": self.run,
            "topic": title,
            "title": title,
            "settings": {"content": {}},
            "status": ContentDraft.Status.READY,
            "check_passed": True,
            "markdown": "## TL;DR\n\nOil it twice a year.\n",
        }
        return ContentDraft.objects.create(**(fields | over))

    def plan(self, day, email=OWNER):
        with mock.patch(GENERATE) as gen:
            res = self.client.post(
                f"{self.base}drafts/",
                {
                    "email": email,
                    "topic": "Caring for oak",
                    "template_id": self.template.id,
                    "scheduled_for": day.isoformat(),
                },
                format="json",
            )
        return res, gen


class PlanTests(Base):
    def test_a_later_day_waits_to_be_written(self):
        res, gen = self.plan(self.today + timedelta(days=5))
        self.assertEqual(res.status_code, 202)
        draft = ContentDraft.objects.get(pk=res.json()["id"])
        self.assertEqual((draft.status, draft.scheduled_for), ("queued", self.today + timedelta(days=5)))
        gen.assert_not_called()

    def test_tomorrow_is_written_now(self):
        res, gen = self.plan(self.today + timedelta(days=1))
        draft = ContentDraft.objects.get(pk=res.json()["id"])
        self.assertEqual(draft.status, "generating")
        gen.assert_called_once_with(draft.id)

    def test_a_past_day_is_refused(self):
        res, gen = self.plan(self.today - timedelta(days=1))
        self.assertEqual(res.status_code, 400)
        gen.assert_not_called()

    def test_planning_needs_a_setup(self):
        res = self.client.post(
            f"{self.base}drafts/",
            {"email": OWNER, "topic": "x", "scheduled_for": (self.today + timedelta(days=3)).isoformat()},
            format="json",
        )
        self.assertEqual(res.status_code, 400)

    def test_due_planned_articles_get_written(self):
        due = self.article(status=ContentDraft.Status.QUEUED, scheduled_for=self.today + timedelta(days=1))
        later = self.article(status=ContentDraft.Status.QUEUED, scheduled_for=self.today + timedelta(days=4))
        with mock.patch("apps.analyzer.services.content_drafts.generate_draft") as gen:
            content_calendar.write_due(today=self.today)
        gen.assert_called_once_with(due.id)
        later.refresh_from_db()
        self.assertEqual(later.status, "queued")


class ItemsTests(Base):
    def test_planned_scheduled_and_published(self):
        planned = self.article(
            "Planned", status=ContentDraft.Status.QUEUED, scheduled_for=self.today + timedelta(days=2)
        )
        scheduled = self.article("Scheduled")
        live = self.article("Live")
        drafted = self.article("Only a draft", scheduled_for=self.today + timedelta(days=3))
        at = timezone.now() + timedelta(days=4)
        Pub.objects.create(
            organization=self.org,
            draft=scheduled,
            platform="wordpress",
            mode="scheduled",
            status="done",
            publish_at=at,
            content_hash="h",
            slug="s",
        )
        Pub.objects.create(
            organization=self.org,
            draft=live,
            platform="wordpress",
            mode="live",
            status="done",
            content_hash="h",
            slug="l",
            url="https://bandra.example/live",
        )
        Pub.objects.create(
            organization=self.org,
            draft=drafted,
            platform="wordpress",
            mode="draft",
            status="done",
            content_hash="h",
            slug="d",
        )
        got = {
            i["title"]: i["kind"]
            for i in article_calendar.items(self.org.id, self.today - timedelta(days=1), 30)
        }
        self.assertEqual(
            got,
            {"Planned": "planned", "Scheduled": "scheduled", "Live": "published", "Only a draft": "planned"},
        )

    def test_a_reschedule_replaces_the_earlier_time(self):
        art = self.article()
        first = timezone.now() + timedelta(days=2)
        Pub.objects.create(
            organization=self.org,
            draft=art,
            platform="wordpress",
            mode="scheduled",
            status="done",
            publish_at=first,
            content_hash="h",
            slug="s",
        )
        Pub.objects.create(
            organization=self.org,
            draft=art,
            platform="wordpress",
            mode="scheduled",
            status="done",
            publish_at=first + timedelta(days=5),
            content_hash="h",
            slug="s",
        )
        days = [i["day"] for i in article_calendar.items(self.org.id, self.today, 30)]
        self.assertEqual(days, [timezone.localtime(first + timedelta(days=5)).date().isoformat()])

    def test_failed_sends_dont_show(self):
        art = self.article()
        Pub.objects.create(
            organization=self.org,
            draft=art,
            platform="wordpress",
            mode="scheduled",
            status="failed",
            publish_at=timezone.now() + timedelta(days=2),
            content_hash="h",
            slug="s",
        )
        self.assertEqual(article_calendar.items(self.org.id, self.today, 30), [])

    def test_endpoint_is_scoped_to_the_brand(self):
        self.article(status=ContentDraft.Status.QUEUED, scheduled_for=self.today + timedelta(days=2))
        ok = self.client.get(
            f"{self.base}calendar/articles/", {"email": OWNER, "start": self.today.isoformat()}
        )
        self.assertEqual(len(ok.json()["items"]), 1)
        other = self.client.get(f"{self.base}calendar/articles/", {"email": STRANGER})
        self.assertEqual(other.status_code, 404)


class ScheduleTests(Base):
    def post(self, items, email=OWNER, platform="wordpress"):
        with mock.patch(START) as start:
            res = self.client.post(
                f"{self.base}calendar/schedule/",
                {"email": email, "platform": platform, "items": items},
                format="json",
            )
        return res, start

    def test_each_article_is_checked_on_its_own(self):
        good, flagged = self.article("Good"), self.article("Flagged", check_passed=False)
        when = (timezone.now() + timedelta(days=2)).isoformat()
        res, start = self.post(
            [
                {"article_id": good.id, "publish_at": when},
                {"article_id": flagged.id, "publish_at": when},
                {"article_id": 999999, "publish_at": when},
            ]
        )
        self.assertEqual(res.status_code, 200)
        results = {r["article_id"]: r["ok"] for r in res.json()["results"]}
        self.assertEqual(results, {good.id: True, flagged.id: False, 999999: False})
        pub = Pub.objects.get()
        self.assertEqual((pub.draft_id, pub.mode), (good.id, "scheduled"))
        start.assert_called_once_with(pub.id)

    def test_bad_input(self):
        art = self.article()
        self.assertEqual(self.post([])[0].status_code, 400)
        self.assertEqual(self.post([{"article_id": art.id, "publish_at": "soon"}])[0].status_code, 400)
        many = [{"article_id": art.id, "publish_at": (timezone.now() + timedelta(days=2)).isoformat()}] * 31
        self.assertEqual(self.post(many)[0].status_code, 400)

    def test_another_account_cannot_schedule(self):
        art = self.article()
        res, start = self.post(
            [{"article_id": art.id, "publish_at": (timezone.now() + timedelta(days=2)).isoformat()}],
            email=STRANGER,
        )
        self.assertEqual(res.status_code, 404)
        start.assert_not_called()

    def test_another_brands_article_is_not_found(self):
        other_org = Organization.objects.create(name="Other", url="https://other.example/", owner_email=OWNER)
        theirs = ContentDraft.objects.create(
            organization=other_org,
            topic="x",
            settings={"content": {}},
            status="ready",
            check_passed=True,
            markdown="x",
        )
        res, start = self.post(
            [{"article_id": theirs.id, "publish_at": (timezone.now() + timedelta(days=2)).isoformat()}]
        )
        self.assertEqual(res.json()["results"][0]["detail"], "Article not found.")
        start.assert_not_called()


class PromptArticleTests(Base):
    def gap(self, **over):
        from apps.analyzer.models import ContentGap

        fields = {
            "organization": self.org,
            "analysis_run": self.run,
            "topic": "Oak furniture care",
            "prompts": [
                {"id": 1, "text": "how to oil oak", "volume": 500},
                {"id": 2, "text": "oak vs teak", "volume": 90},
            ],
        }
        return ContentGap.objects.create(**(fields | over))

    def create(self, body, email=OWNER):
        with mock.patch(GENERATE):
            return self.client.post(f"{self.base}drafts/", {"email": email, **body}, format="json")

    def test_ticked_prompts_from_the_gap_become_the_target(self):
        gap = self.gap()
        res = self.create(
            {"gap_id": gap.id, "prompts": ["oak vs teak", "made up prompt"], "template_id": self.template.id}
        )
        self.assertEqual(res.status_code, 202)
        draft = ContentDraft.objects.get(pk=res.json()["id"])
        self.assertEqual(
            (draft.topic, [p["text"] for p in draft.prompts]), ("Oak furniture care", ["oak vs teak"])
        )
        gap.refresh_from_db()
        self.assertEqual((gap.status, gap.draft_id), ("drafted", draft.id))

    def test_another_brands_gap_is_not_found(self):
        other = Organization.objects.create(name="Other", url="https://other.example/", owner_email=OWNER)
        gap = self.gap(organization=other, analysis_run=None)
        self.assertEqual(self.create({"gap_id": gap.id}).status_code, 404)
        self.assertEqual(
            self.create({"gap_id": self.gap().id, "prompts": ["nothing matches"]}).status_code, 400
        )
