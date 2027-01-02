"""Cited URLs: the pages AI answers cite for a brand (GET runs/s/<slug>/cited-urls/)."""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, PromptCitation, PromptResult, PromptTrack
from apps.analyzer.services import cited_urls as cu
from apps.analyzer.services.prompt_kpis import prompt_kpis, window_for_days
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

OWNER = "owner@brand.in"


class CitedUrlsCase(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://brand.in", email=OWNER, brand_name="Brand", organization=self.org, status="complete"
        )
        self.track = PromptTrack.objects.create(analysis_run=self.run, prompt_text="best 3d store")

    def answer(self, *urls, engine="chatgpt", days_ago=1, text="an answer", track=None, kind="other"):
        # Its own prompt unless one is given: a prompt's newer answer replaces its older one.
        track = track or PromptTrack.objects.create(analysis_run=self.run, prompt_text=self.track.prompt_text)
        r = PromptResult.objects.create(prompt_track=track, engine=engine, response_text=text)
        PromptResult.objects.filter(pk=r.pk).update(checked_at=timezone.now() - timedelta(days=days_ago))
        for url in urls:
            domain = url.split("/")[2].removeprefix("www.")
            PromptCitation.objects.create(
                prompt_result=r,
                url=url,
                domain=domain,
                title=f"Title of {url}",
                is_brand=kind == "owned",
                is_competitor=kind == "competitor",
            )
        return r

    def report(self, days=30):
        return cu.cited_urls(self.run, window_for_days(days))

    def row(self, report, url):
        return next(r for r in report["urls"] if r["url"] == url)


class SameAsOverviewTests(CitedUrlsCase):
    def test_a_re_run_prompt_counts_once_and_matches_the_citation_share(self):
        self.answer("https://brand.in/old", kind="owned", days_ago=5, track=self.track)
        self.answer("https://brand.in/a", kind="owned", track=self.track)
        self.answer("https://blog.com/b", "https://blog.com/c", engine="claude", track=self.track)
        summary = self.report()["summary"]
        self.assertEqual((summary["owned"], summary["citations"]), (1, 3))
        share = prompt_kpis(self.run, window_for_days(30))["citation_share"]["value"]
        self.assertEqual(round(summary["owned"] / summary["citations"] * 100, 1), share)


class GroupingTests(CitedUrlsCase):
    def test_same_page_with_tracking_bits_is_one_row(self):
        self.answer("https://www.x.com/guide/", "https://x.com/guide?utm_source=chatgpt.com")
        self.answer("https://x.com/guide#top")
        report = self.report()
        self.assertEqual(len(report["urls"]), 1)
        self.assertEqual(report["urls"][0]["citations"], 3)
        self.assertEqual(report["urls"][0]["answers"], 2)

    def test_kind_owned_competitor_third_party(self):
        self.answer("https://brand.in/a", kind="owned")
        self.answer("https://rival.in/b", kind="competitor")
        self.answer("https://blog.com/c")
        report = self.report()
        kinds = {r["url"]: r["kind"] for r in report["urls"]}
        self.assertEqual(
            kinds,
            {
                "https://brand.in/a": "owned",
                "https://rival.in/b": "competitor",
                "https://blog.com/c": "third_party",
            },
        )
        self.assertEqual(
            report["summary"],
            {
                "citations": 3,
                "owned": 1,
                "competitor": 1,
                "third_party": 1,
                "pages": {"owned": 1, "competitor": 1, "third_party": 1},
                "urls": 3,
                "domains": 3,
            },
        )

    def test_engines_and_prompts_that_cite_it(self):
        other = PromptTrack.objects.create(analysis_run=self.run, prompt_text="cheap 3d printer")
        self.answer("https://x.com/a", engine="chatgpt")
        self.answer("https://x.com/a", engine="perplexity", track=other)
        row = self.row(self.report(), "https://x.com/a")
        self.assertEqual(row["engines"], ["chatgpt", "perplexity"])
        self.assertEqual(sorted(row["prompts"]), ["best 3d store", "cheap 3d printer"])

    def test_most_cited_first(self):
        self.answer("https://x.com/one")
        self.answer("https://x.com/two")
        self.answer("https://x.com/two")
        self.assertEqual(
            [r["url"] for r in self.report()["urls"]], ["https://x.com/two", "https://x.com/one"]
        )


class StatusTests(CitedUrlsCase):
    def test_no_earlier_answers_means_no_status(self):
        self.answer("https://x.com/a")
        report = self.report()
        self.assertFalse(report["compared"])
        self.assertIsNone(report["urls"][0]["status"])

    def test_new_up_down_steady_lost(self):
        # Previous 30 days (31-60 days ago): up 1, down 2, steady 1, lost 1.
        self.answer(
            "https://x.com/up",
            "https://x.com/down",
            "https://x.com/steady",
            "https://x.com/lost",
            days_ago=40,
        )
        self.answer("https://x.com/down", days_ago=45)
        # Last 30 days: new 1, up 2, down 1, steady 1.
        self.answer("https://x.com/new", "https://x.com/up", "https://x.com/down", "https://x.com/steady")
        self.answer("https://x.com/up")
        report = self.report()
        self.assertTrue(report["compared"])
        status = {
            r["url"].rsplit("/", 1)[1]: (r["status"], r["citations"], r["previous"]) for r in report["urls"]
        }
        self.assertEqual(
            status,
            {
                "new": ("new", 1, 0),
                "up": ("increased", 2, 1),
                "down": ("decreased", 1, 2),
                "steady": ("steady", 1, 1),
                "lost": ("lost", 0, 1),
            },
        )
        self.assertEqual(report["urls"][-1]["url"], "https://x.com/lost")  # lost pages come last

    def test_lost_page_keeps_the_engines_that_used_to_cite_it(self):
        self.answer("https://x.com/a", engine="gemini", days_ago=40)
        self.answer("https://x.com/b")
        self.assertEqual(self.row(self.report(), "https://x.com/a")["engines"], ["gemini"])


class WhatCountsTests(CitedUrlsCase):
    def test_google_rows_empty_answers_and_deleted_prompts_are_left_out(self):
        self.answer("https://x.com/google", engine="google")
        self.answer("https://x.com/empty", text="")
        gone = PromptTrack.objects.create(analysis_run=self.run, prompt_text="old", deleted_at=timezone.now())
        self.answer("https://x.com/deleted", track=gone)
        self.answer("https://x.com/kept")
        self.assertEqual([r["url"] for r in self.report()["urls"]], ["https://x.com/kept"])

    def test_answers_older_than_both_windows_are_ignored(self):
        self.answer("https://x.com/ancient", days_ago=90)
        self.assertEqual(self.report()["urls"], [])

    def test_row_limit(self):
        for i in range(cu.MAX_ROWS + 5):
            PromptCitation.objects.create(
                prompt_result=self.answer(), url=f"https://x.com/p{i}", domain="x.com"
            )
        report = self.report()
        self.assertEqual(len(report["urls"]), cu.MAX_ROWS)
        self.assertEqual(report["summary"]["urls"], cu.MAX_ROWS + 5)
        self.assertEqual(report["total_rows"], cu.MAX_ROWS + 5)


class ViewTests(CitedUrlsCase):
    def get(self, query=""):
        return APIClient().get(f"/api/analyzer/runs/s/{self.run.slug}/cited-urls/{query}")

    def test_returns_the_report(self):
        self.answer("https://x.com/a")
        res = self.get("?days=7")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["days"], 7)
        self.assertEqual(res.json()["urls"][0]["url"], "https://x.com/a")

    def test_bad_days_is_400(self):
        self.assertEqual(self.get("?days=0").status_code, 400)
        self.assertEqual(self.get("?days=abc").status_code, 400)

    def test_unknown_brand_and_a_signed_in_stranger_are_404(self):
        self.assertEqual(APIClient().get("/api/analyzer/runs/s/nope/cited-urls/").status_code, 404)
        with signed_in("stranger@other.com"):
            self.assertEqual(self.get().status_code, 404)


class CitationSourcesTotalTests(CitedUrlsCase):
    def test_total_domains_counts_every_site_not_just_the_top_40(self):
        for i in range(45):
            self.answer(f"https://site{i}.com/a")
        self.answer("https://site0.com/b")
        res = APIClient().get(f"/api/analyzer/runs/s/{self.run.slug}/citations/")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(len(res.json()["domains"]), 40)
        self.assertEqual(res.json()["total_domains"], 45)


class FocusTests(CitedUrlsCase):
    """Start here: the outside pages behind the top buying prompts."""

    def prompt(self, text, intent="transactional", prompt_type="organic"):
        return PromptTrack.objects.create(
            analysis_run=self.run, prompt_text=text, intent=intent, prompt_type=prompt_type
        )

    def focus(self):
        return self.report()["focus"]

    def test_lists_the_most_cited_page_of_each_outside_site(self):
        buy = self.prompt("buy 3d prints")
        self.answer("https://a.com/1", "https://a.com/2", "https://b.com/x", track=buy)
        self.answer("https://a.com/2", engine="claude", track=buy)
        self.assertEqual(
            self.focus(), {"prompts": ["buy 3d prints"], "urls": ["https://a.com/2", "https://b.com/x"]}
        )

    def test_leaves_out_learning_prompts_and_the_sites_of_you_and_competitors(self):
        self.answer("https://learn.com/x", track=self.prompt("what is 3d", intent="informational"))
        self.answer("https://brand.in/a", track=self.prompt("buy a"), kind="owned")
        self.answer("https://rival.com/a", track=self.prompt("buy b"), kind="competitor")
        self.assertEqual(self.focus(), {"prompts": [], "urls": []})

    def test_a_comparison_prompt_is_a_buying_prompt(self):
        versus = self.prompt("a vs b", intent="informational", prompt_type="competitive")
        self.answer("https://a.com/1", track=versus)
        self.assertEqual(self.focus()["urls"], ["https://a.com/1"])

    def test_keeps_to_five_prompts_and_five_pages(self):
        for i in range(7):
            self.answer(f"https://s{i}.com/", track=self.prompt(f"buy {i}"))
        focus = self.focus()
        self.assertEqual((len(focus["prompts"]), len(focus["urls"])), (5, 5))
