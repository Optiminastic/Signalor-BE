"""Content calendar: planning entries, keyword data, the week view, writing due entries, publishing.

Run: python manage.py test apps.analyzer.tests.test_content_calendar --settings=config.settings.test
"""

from datetime import date, timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, ContentDraft, ContentGap
from apps.analyzer.services import content_calendar
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"
D4S = "apps.integrations.services.dataforseo"


class CalendarFixture(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete"
        )
        self.client = APIClient()
        self.cal = f"/api/analyzer/runs/s/{self.run.slug}/content/calendar/"
        self.drafts = f"/api/analyzer/runs/s/{self.run.slug}/content/drafts/"
        self.today = timezone.localdate()

    def add(self, keyword="hotels near mumbai airport", day=None, email=OWNER, volume=6100, kd=24):
        day = day or self.today + timedelta(days=2)
        with (
            mock.patch(f"{D4S}.fetch_search_volume", return_value={keyword.lower(): volume}) as vol,
            mock.patch(f"{D4S}.fetch_keyword_difficulty", return_value={keyword.lower(): kd}),
        ):
            res = self.client.post(
                self.cal,
                {"email": email, "keyword": keyword, "scheduled_for": day.isoformat()},
                format="json",
            )
        return res, vol


class PlanEntryTests(CalendarFixture):
    def test_owner_plans_a_keyword_with_its_demand(self):
        res, _ = self.add()
        self.assertEqual(res.status_code, 201)
        d = ContentDraft.objects.get()
        self.assertEqual(d.status, ContentDraft.Status.QUEUED)
        self.assertEqual((d.keyword, d.topic), ("hotels near mumbai airport", "hotels near mumbai airport"))
        self.assertEqual((d.search_volume, d.keyword_difficulty), (6100, 24))
        self.assertEqual(d.scheduled_for, self.today + timedelta(days=2))

    def test_owner_plans_a_prompt_and_the_writer_picks_the_keyword_later(self):
        with mock.patch(f"{D4S}.fetch_search_volume") as vol:
            res = self.client.post(
                self.cal,
                {
                    "email": OWNER,
                    "prompt": "  How much does   screen printing cost in India? ",
                    "scheduled_for": self.today.isoformat(),
                },
                format="json",
            )
        self.assertEqual(res.status_code, 201)
        d = ContentDraft.objects.get(pk=res.json()["id"])
        self.assertEqual(d.topic, "How much does screen printing cost in India?")
        self.assertEqual(
            d.prompts, [{"text": "How much does screen printing cost in India?", "volume": None}]
        )
        self.assertEqual((d.keyword, d.search_volume, d.status), ("", None, ContentDraft.Status.QUEUED))
        vol.assert_not_called()

    def test_month_range_returns_six_weeks_and_caps_larger_requests(self):
        near, far = self.today + timedelta(days=3), self.today + timedelta(days=30)
        for day in (near, far):
            self.add(keyword=f"k {day}", day=day)
        start = self.today.isoformat()
        week = self.client.get(self.cal, {"email": OWNER, "start": start}).json()
        month = self.client.get(self.cal, {"email": OWNER, "start": start, "days": 42}).json()
        capped = self.client.get(self.cal, {"email": OWNER, "start": start, "days": 999}).json()
        self.assertEqual((week["days"], len(week["entries"])), (7, 1))
        self.assertEqual((month["days"], len(month["entries"])), (42, 2))
        self.assertEqual(capped["days"], 42)
        self.assertIn("funnel", month["entries"][0])

    def test_taken_off_the_calendar_it_waits_in_unscheduled(self):
        res, _ = self.add(keyword="bandra cafes")
        d = ContentDraft.objects.get(pk=res.json()["id"])
        url = f"/api/analyzer/runs/s/{self.run.slug}/content/drafts/{d.id}/"
        self.assertEqual(
            self.client.patch(url, {"email": OWNER, "scheduled_for": None}, format="json").status_code, 200
        )
        body = self.client.get(self.cal, {"email": OWNER}).json()
        self.assertEqual([e["id"] for e in body["unscheduled"]], [d.id])
        self.assertEqual(body["entries"], [])

    def test_owner_deletes_an_entry_and_its_gap_reopens_but_others_cannot(self):
        res, _ = self.add(keyword="bandra cafes")
        d = ContentDraft.objects.get(pk=res.json()["id"])
        gap = ContentGap.objects.create(organization=self.org, topic="Cafes", status="drafted", draft=d)
        url = f"/api/analyzer/runs/s/{self.run.slug}/content/drafts/{d.id}/"
        self.assertEqual(self.client.delete(f"{url}?email={STRANGER}").status_code, 404)
        d.status = ContentDraft.Status.GENERATING
        d.save()
        self.assertEqual(self.client.delete(f"{url}?email={OWNER}").status_code, 409)
        d.status = ContentDraft.Status.QUEUED
        d.save()
        self.assertEqual(self.client.delete(f"{url}?email={OWNER}").status_code, 204)
        self.assertFalse(ContentDraft.objects.filter(pk=d.id).exists())
        gap.refresh_from_db()
        self.assertEqual((gap.status, gap.draft_id), ("open", None))

    def test_planning_an_idea_takes_it_out_of_the_open_ideas_once(self):
        gap = ContentGap.objects.create(organization=self.org, topic="Costs", status="open")
        body = {
            "email": OWNER,
            "prompt": "How much?",
            "scheduled_for": self.today.isoformat(),
            "gap_id": gap.id,
        }
        res = self.client.post(self.cal, body, format="json")
        self.assertEqual(res.status_code, 201)
        gap.refresh_from_db()
        self.assertEqual((gap.status, gap.draft_id), ("drafted", res.json()["id"]))
        self.assertEqual(self.client.post(self.cal, body, format="json").status_code, 409)
        self.assertEqual(ContentDraft.objects.count(), 1)
        other = Organization.objects.create(name="Other", url="https://o.example/", owner_email=STRANGER)
        theirs = ContentGap.objects.create(organization=other, topic="X", status="open")
        res = self.client.post(self.cal, {**body, "gap_id": theirs.id}, format="json")
        self.assertEqual(res.status_code, 409)

    def test_blank_or_too_long_prompt_is_refused(self):
        day = self.today.isoformat()
        for prompt in ("   ", "x" * 301):
            res = self.client.post(
                self.cal, {"email": OWNER, "prompt": prompt, "scheduled_for": day}, format="json"
            )
            self.assertEqual(res.status_code, 400)

    def test_keyword_data_outage_still_plans_the_entry(self):
        with (
            mock.patch(f"{D4S}.fetch_search_volume", side_effect=RuntimeError("402")),
            mock.patch(f"{D4S}.fetch_keyword_difficulty", side_effect=RuntimeError("402")),
        ):
            res = self.client.post(
                self.cal,
                {"email": OWNER, "keyword": "bandra cafes", "scheduled_for": self.today.isoformat()},
                format="json",
            )
        self.assertEqual(res.status_code, 201)
        self.assertIsNone(ContentDraft.objects.get().search_volume)

    def test_past_far_future_bad_day_and_blank_keyword_are_refused(self):
        for day in (self.today - timedelta(days=1), self.today + timedelta(days=200)):
            self.assertEqual(self.add(day=day)[0].status_code, 400)
        bad = self.client.post(
            self.cal, {"email": OWNER, "keyword": "x", "scheduled_for": "soon"}, format="json"
        )
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(self.add(keyword="   ")[0].status_code, 400)
        self.assertFalse(ContentDraft.objects.exists())

    def test_stranger_cannot_plan_or_see_the_calendar(self):
        res, vol = self.add(email=STRANGER)
        self.assertEqual(res.status_code, 404)
        vol.assert_not_called()  # no paid lookup for a refused request
        self.assertEqual(self.client.get(self.cal, {"email": STRANGER}).status_code, 404)


class WeekViewTests(CalendarFixture):
    def test_week_shows_only_its_seven_days_and_the_totals(self):
        start = date(2026, 12, 7)
        inside = ContentDraft.objects.create(
            organization=self.org, topic="in", scheduled_for=date(2026, 12, 13)
        )
        ContentDraft.objects.create(
            organization=self.org, topic="next week", scheduled_for=date(2026, 12, 14)
        )
        ContentDraft.objects.create(organization=self.org, topic="live", status="published")
        ContentDraft.objects.create(organization=self.org, topic="planned", status="queued")
        other = Organization.objects.create(name="Other", url="https://o.example/", owner_email=STRANGER)
        ContentDraft.objects.create(organization=other, topic="theirs", scheduled_for=date(2026, 12, 8))
        body = self.client.get(self.cal, {"email": OWNER, "start": start.isoformat()}).json()
        self.assertEqual([e["id"] for e in body["entries"]], [inside.id])
        self.assertEqual((body["published"], body["queued"]), (1, 1))
        self.assertEqual(body["start"], "2026-12-07")

    def test_default_week_starts_on_this_monday(self):
        body = self.client.get(self.cal, {"email": OWNER}).json()
        self.assertEqual(body["start"], (self.today - timedelta(days=self.today.weekday())).isoformat())


class WritingTests(CalendarFixture):
    def test_due_entries_are_written_and_later_ones_wait(self):
        due = ContentDraft.objects.create(
            organization=self.org, topic="due", status="queued", scheduled_for=self.today + timedelta(days=1)
        )
        later = ContentDraft.objects.create(
            organization=self.org,
            topic="later",
            status="queued",
            scheduled_for=self.today + timedelta(days=5),
        )
        with mock.patch("apps.analyzer.services.content_drafts.generate_draft") as gen:
            self.assertEqual(content_calendar.write_due(), 1)
        gen.assert_called_once_with(due.id)
        later.refresh_from_db()
        self.assertEqual(later.status, "queued")

    def test_write_now_starts_a_queued_entry_once(self):
        d = ContentDraft.objects.create(organization=self.org, topic="t", status="queued")
        url = f"{self.drafts}{d.id}/write/"
        with mock.patch("apps.analyzer.services.content_drafts.start_generation") as start:
            first = self.client.post(url, {"email": OWNER}, format="json")
            again = self.client.post(url, {"email": OWNER}, format="json")
            stranger = self.client.post(url, {"email": STRANGER}, format="json")
        self.assertEqual((first.status_code, again.status_code, stranger.status_code), (202, 409, 404))
        start.assert_called_once_with(d.id)


class PublishAndScheduleTests(CalendarFixture):
    def test_mark_published_with_an_own_site_url(self):
        d = ContentDraft.objects.create(organization=self.org, topic="t", status="ready")
        url = f"{self.drafts}{d.id}/publish/"
        off_site = self.client.post(url, {"email": OWNER, "url": "https://evil.example/x"}, format="json")
        self.assertEqual(off_site.status_code, 400)
        ok = self.client.post(url, {"email": OWNER, "url": "https://bandra.example/bkc"}, format="json")
        self.assertEqual(ok.status_code, 200)
        d.refresh_from_db()
        self.assertEqual((d.status, d.published_url), ("published", "https://bandra.example/bkc"))
        self.assertIsNotNone(d.published_at)

    def test_unwritten_drafts_cannot_be_published_and_strangers_are_refused(self):
        d = ContentDraft.objects.create(organization=self.org, topic="t", status="queued")
        url = f"{self.drafts}{d.id}/publish/"
        self.assertEqual(self.client.post(url, {"email": OWNER}, format="json").status_code, 409)
        d.status = "ready"
        d.save()
        self.assertEqual(self.client.post(url, {"email": STRANGER}, format="json").status_code, 404)

    def test_schedule_and_unschedule_a_ready_draft(self):
        d = ContentDraft.objects.create(organization=self.org, topic="t", status="ready")
        url = f"{self.drafts}{d.id}/"
        day = (self.today + timedelta(days=3)).isoformat()
        self.client.patch(url, {"email": OWNER, "scheduled_for": day}, format="json")
        d.refresh_from_db()
        self.assertEqual(d.scheduled_for.isoformat(), day)
        past = self.client.patch(
            url,
            {"email": OWNER, "scheduled_for": (self.today - timedelta(days=2)).isoformat()},
            format="json",
        )
        self.assertEqual(past.status_code, 400)
        self.client.patch(url, {"email": OWNER, "scheduled_for": ""}, format="json")
        d.refresh_from_db()
        self.assertIsNone(d.scheduled_for)
