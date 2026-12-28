"""The Competitors page and a competitor's detail page (services/competitor_compare.py, competitor_audit.py)."""

from datetime import timedelta
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import (
    AnalysisRun,
    CompetitorAudit,
    GeoPillarScore,
    PromptCitation,
    PromptResult,
    PromptTrack,
)
from apps.analyzer.pipeline.robots_rules import blocking_lines
from apps.analyzer.services import competitor_audit
from apps.analyzer.services import competitor_compare as cc
from apps.analyzer.services.geo_pillars import cited, engine
from apps.analyzer.services.geo_pillars.measures import Signals
from apps.analyzer.services.page_preview import BLOCKED_MESSAGE
from apps.analyzer.services.prompt_kpis import prompt_kpis, window_for_days
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

OWNER = "owner@acme.example"


class Case(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.example", owner_email=OWNER)
        self.run_ = AnalysisRun.objects.create(
            url="https://acme.example",
            email=OWNER,
            brand_name="Acme Lamps",
            organization=self.org,
            status="complete",
        )
        self.rival = self.run_.competitors.create(name="Glowbug", url="https://www.glowbug.example")
        self.other = self.run_.competitors.create(name="Brightly", url="https://brightly.example")
        self.desk = PromptTrack.objects.create(analysis_run=self.run_, prompt_text="best desk lamp")
        self.gift = PromptTrack.objects.create(analysis_run=self.run_, prompt_text="lamp as a gift")

    def answer(self, track, engine_name, text, *links, days_ago=1):
        row = PromptResult.objects.create(
            prompt_track=track, engine=engine_name, response_text=text, brand_mentioned="Acme Lamps" in text
        )
        PromptResult.objects.filter(pk=row.pk).update(checked_at=timezone.now() - timedelta(days=days_ago))
        for url in links:
            domain = url.split("/")[2]
            PromptCitation.objects.create(
                prompt_result=row, url=url, domain=domain, is_brand=domain == "acme.example"
            )
        return row

    def compare(self, **query):
        path = reverse("analyzer:competitor-compare", args=[self.run_.slug, self.rival.pk])
        return APIClient().get(path, query)


class CompareTests(Case):
    def setUp(self):
        super().setUp()
        self.answer(self.desk, "chatgpt", "Glowbug only.", days_ago=9)
        self.missing = self.answer(
            self.desk, "claude", "Glowbug is good.", "https://glowbug.example/blog/desk?utm_source=x"
        )
        self.weak = self.answer(
            self.desk,
            "chatgpt",
            "Glowbug, then Acme Lamps.",
            "https://shop.glowbug.example/",
            "https://acme.example/a",
        )
        self.unique = self.answer(self.gift, "claude", "Acme Lamps or Brightly.", "https://acme.example/b")

    def test_same_numbers_as_the_overview(self):
        data = self.compare().json()
        kpis = prompt_kpis(self.run_, window_for_days(30))
        self.assertEqual(data["you"]["visibility"], kpis["ai_visibility"]["value"])
        self.assertEqual(data["you"]["share_of_voice"], kpis["competitive_share_of_voice"]["value"])
        board = {row["name"]: row["visibility"] for row in kpis["leaderboard"]}
        self.assertEqual({b["name"]: b["visibility"] for b in data["brands"]}, board)
        self.assertEqual(data["based_on"]["answers"], 3)

    def test_places_and_first(self):
        data = self.compare().json()
        places = {a["id"]: (a["you"], a["rival"]) for a in data["answers"]}
        self.assertEqual(
            places, {self.missing.pk: (None, 1), self.weak.pk: (2, 1), self.unique.pk: (1, None)}
        )
        self.assertEqual((data["you"]["first"], data["rival"]["first"]), (1, 2))
        self.assertEqual((data["you"]["position"], data["rival"]["position"]), (1.5, 1.0))

    def test_trend_ends_on_todays_numbers(self):
        trend = self.compare().json()["trend"]
        self.assertEqual(len(trend), 2)
        self.assertEqual(trend[0]["you"]["visibility"], 0.0)
        data = self.compare().json()
        self.assertEqual(trend[-1]["rival"], {k: data["rival"][k] for k in trend[-1]["rival"]})

    def test_their_pages_and_yours_for_the_same_prompts(self):
        data = self.compare().json()
        pages = {p["url"]: p for p in data["pages"]}
        blog = pages["https://glowbug.example/blog/desk"]
        self.assertEqual((blog["kind"], blog["answers"]), ("guide", [self.missing.pk]))
        self.assertEqual(blog["your_page"], "https://acme.example/a")  # used for the same prompt
        self.assertEqual(pages["https://shop.glowbug.example/"]["kind"], "home")
        self.assertEqual(data["rival"]["citations"], sum(p["citations"] for p in data["pages"]))

    def test_engine_filter(self):
        data = self.compare(engine="claude").json()
        self.assertEqual({a["engine"] for a in data["answers"]}, {"claude"})
        self.assertEqual(self.compare(engine="nope").status_code, 400)
        self.assertEqual(self.compare(days="soon").status_code, 400)

    def test_new_answers_are_not_hidden_by_the_cache(self):
        self.assertEqual(self.compare().json()["based_on"]["answers"], 3)
        self.answer(self.gift, "gemini", "Neither.")
        self.assertEqual(self.compare().json()["based_on"]["answers"], 4)

    def test_no_answers_yet(self):
        PromptResult.objects.all().delete()
        data = self.compare().json()
        self.assertIsNone(data["you"]["visibility"])
        self.assertEqual((data["trend"], data["pages"]), ([], []))

    def test_summary(self):
        data = APIClient().get(reverse("analyzer:competitor-summary", args=[self.run_.slug])).json()
        self.assertEqual([c["name"] for c in data["competitors"]], ["Glowbug", "Brightly"])
        self.assertEqual([c["ahead_on"] for c in data["competitors"]], [1, 0])
        self.assertEqual([p["competitor_id"] for p in data["behind_on"]], [self.rival.pk])

    def test_other_accounts_and_other_brands_get_404(self):
        stranger = AnalysisRun.objects.create(url="https://x.example", brand_name="X")
        foreign = stranger.competitors.create(name="Y", url="https://y.example")
        path = reverse("analyzer:competitor-compare", args=[self.run_.slug, foreign.pk])
        self.assertEqual(APIClient().get(path).status_code, 404)
        with patch("core.auth.identity.verified_email", return_value="stranger@else.example"):
            for name, args in (
                ("competitor-summary", []),
                ("competitor-compare", [self.rival.pk]),
                ("competitor-sources", [self.rival.pk]),
                ("competitor-site-audit", [self.rival.pk]),
            ):
                path = reverse(f"analyzer:{name}", args=[self.run_.slug, *args])
                self.assertEqual(APIClient().get(path).status_code, 404, name)

    def test_the_brand_itself_is_not_a_rival(self):
        own = self.run_.competitors.create(name="Acme Lamps", url="https://acme.example")
        path = reverse("analyzer:competitor-compare", args=[self.run_.slug, own.pk])
        self.assertEqual(APIClient().get(path).status_code, 404)


@override_settings(GEO_PILLARS_ENABLED=True)
class SiteAuditTests(Case):
    def setUp(self):
        super().setUp()
        self.path = reverse("analyzer:competitor-site-audit", args=[self.run_.slug, self.rival.pk])
        # The job is run by hand here, never on a thread.
        patcher = patch.object(competitor_audit.queue, "is_eager", return_value=False)
        patcher.start()
        self.addCleanup(patcher.stop)
        sender = patch.object(competitor_audit.queue, "send", return_value=True)
        self.send = sender.start()
        self.addCleanup(sender.stop)

    def post(self, email=OWNER):
        with signed_in(email):
            return APIClient().post(self.path)

    def test_reading_never_starts_it(self):
        self.assertEqual(APIClient().get(self.path).json()["status"], "none")
        self.send.assert_not_called()

    def test_only_the_owner_starts_it_and_only_once(self):
        self.assertEqual(self.post("stranger@else.example").status_code, 404)
        self.send.assert_not_called()
        self.assertEqual(self.post().json()["status"], "measuring")
        self.post()
        self.send.assert_called_once()

    def _measure(self, **kwargs):
        self.post()
        with patch.object(
            competitor_audit.runner, "measure_site", return_value=(Signals("Glowbug", []), ""), **kwargs
        ) as site:
            competitor_audit.measure_safely(*self.send.call_args.args[1:])
        return site

    def test_kept_for_a_month(self):
        self.answer(self.desk, "claude", "Glowbug.", "https://glowbug.example/x")
        site = self._measure()
        self.assertEqual(site.call_args.args[:2], ("https://www.glowbug.example", "Glowbug"))
        self.assertEqual(site.call_args.args[3], competitor_audit.runner.InAnswers(100.0, 100.0, 1))
        data = APIClient().get(self.path).json()
        self.assertEqual((data["status"], len(data["rival"]["pillars"])), ("ready", 10))
        self.post()
        self.send.assert_called_once()
        old = timezone.now() - timedelta(days=31)
        CompetitorAudit.objects.update(measured_at=old, started_at=old)
        data = APIClient().get(self.path).json()
        self.assertEqual(data["status"], "none")
        self.assertIsNotNone(data["rival"])  # the old result stays readable meanwhile
        self.post()
        self.assertEqual(self.send.call_count, 2)

    def test_says_why_a_site_was_not_read(self):
        read = {"loads": True, "error": ""}
        shut = {"loads": False, "error": BLOCKED_MESSAGE}
        down = {"loads": False, "error": "Couldn't reach the page."}
        for site, want in (([read, shut], ""), ([shut], "blocked"), ([down], "failed"), ([], "failed")):
            self.assertEqual(competitor_audit._unread(site), want)

    def test_failure_is_shown_and_not_retried_at_once(self):
        self._measure(side_effect=RuntimeError("down"))
        self.assertEqual(APIClient().get(self.path).json()["status"], "failed")
        self.post()
        self.send.assert_called_once()
        CompetitorAudit.objects.update(started_at=timezone.now() - timedelta(minutes=11))
        self.assertEqual(self.post().json()["status"], "measuring")

    def test_a_job_that_died_reads_as_failed(self):
        self.post()
        CompetitorAudit.objects.update(started_at=timezone.now() - timedelta(minutes=11))
        self.assertEqual(APIClient().get(self.path).json()["status"], "failed")

    def test_monthly_limit(self):
        with patch.object(competitor_audit, "MAX_A_MONTH", 0):
            self.assertEqual(self.post().status_code, 429)
        self.send.assert_not_called()


class SourcesTests(Case):
    def _get(self):
        path = reverse("analyzer:competitor-sources", args=[self.run_.slug, self.rival.pk])
        return APIClient().get(path).json()

    def test_pages_naming_either_brand(self):
        self.assertFalse(self._get()["ready"])

        def page(site, you, names, quotes):
            return {
                "url": f"https://{site}/a",
                "site": site,
                "title": "T",
                "answers": 2,
                "you": you,
                "names": names,
                "quotes": quotes,
            }

        GeoPillarScore.objects.create(
            analysis_run=self.run_,
            version=engine.VERSION,
            cited={
                "opened": 9,
                "naming": [
                    page("reddit.com", False, ["Glowbug"], {"Glowbug": "I like Glowbug"}),
                    page("news.example", True, [], {cited.YOU: "Acme Lamps is"}),
                    page("only.example", False, ["Brightly"], {}),
                ],
            },
        )
        data = self._get()
        self.assertEqual([p["site"] for p in data["pages"]], ["reddit.com", "news.example"])
        self.assertEqual(
            (data["pages"][0]["type"], data["pages"][0]["rival_quote"]), ("forums", "I like Glowbug")
        )
        self.assertTrue(data["pages"][1]["you"])
        path = reverse("analyzer:geo-pillars", args=[self.run_.slug])
        self.assertNotIn("naming", APIClient().get(path).json()["cited"])


class PureTests(SimpleTestCase):
    def test_page_kind(self):
        for path, kind in {
            "": "home",
            "/": "home",
            "/blog/best-index-funds": "guide",
            "/calculators/sip-calculator": "tool",
            "/stocks/compare": "comparison",
            "/products/desk-lamp": "product",
            "/careers": "other",
        }.items():
            self.assertEqual(cc.page_kind(f"https://a.example{path}"), kind, path)

    def test_blocking_lines(self):
        text = "User-agent: GPTBot\nDisallow: /\n\nUser-agent: *\nAllow: /\n\nSitemap: x"
        self.assertEqual(blocking_lines(text, ["GPTBot", "ClaudeBot"]), "User-agent: GPTBot\nDisallow: /")
        everyone = "User-agent: *\nDisallow: /  # closed"
        self.assertEqual(blocking_lines(everyone, ["GPTBot"]), "User-agent: *\nDisallow: /")
        self.assertEqual(blocking_lines("User-agent: *\nDisallow: /cart", ["GPTBot"]), "")

    def test_quote(self):
        words = cited.quote(
            "word " * 60 + "went with Glowbug because it is quick " + "tail " * 60, ["glowbug"]
        )
        self.assertIn("went with Glowbug because", words)
        self.assertLess(len(words), 200)
        self.assertEqual(cited.quote("nothing", ["glowbug"]), "")
