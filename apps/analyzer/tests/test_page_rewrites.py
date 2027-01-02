"""Titles kept from the crawl, and new ones written once for the pages of a fix."""

from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.accounts.models import Subscription
from apps.analyzer.models import AnalysisRun, Recommendation
from apps.analyzer.services import page_rewrites
from apps.analyzer.services.page_rewrites import Rewrite, RewritePlan
from apps.analyzer.site_audit import mapping, page_values
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

OWNER = "owner@brand.in"
ASK = "apps.analyzer.services.page_rewrites.ask_structured"
SHARED = "Brand | Market Research"
GOOD = ["Ad testing for new campaigns | Brand", "Brand health tracking services | Brand"]


def crawl(*pages):
    return {"status": "done", "pages": list(pages)}


class PageValuesTests(SimpleTestCase):
    def test_keeps_the_title_and_heading_of_each_named_page(self):
        read = crawl({"url": "https://b.in/a", "title": " Brand  | X ", "h1": ["Ad testing"]})
        found = page_values.evidence("title_duplicate", ["https://b.in/a", "https://b.in/gone"], read)
        self.assertEqual(
            found,
            {
                "field": "title",
                "values": [{"url": "https://b.in/a", "value": "Brand | X", "about": "Ad testing"}],
            },
        )

    def test_missing_text_is_empty_and_a_status_is_kept_as_text(self):
        read = crawl({"url": "https://b.in/a", "status": 404, "meta_description": None})
        about_text = page_values.evidence("description_missing", ["https://b.in/a"], read)
        self.assertEqual(about_text["values"][0]["value"], "")
        status = page_values.evidence("http4xx", ["https://b.in/a"], read)
        self.assertEqual((status["field"], status["values"][0]["value"]), ("status", "404"))

    def test_nothing_for_other_findings_or_a_failed_crawl(self):
        read = crawl({"url": "https://b.in/a", "title": "T"})
        self.assertEqual(page_values.evidence("slow_page", ["https://b.in/a"], read), {})
        self.assertEqual(page_values.evidence("title_missing", ["https://b.in/a"], {"status": "error"}), {})

    def test_an_analysis_puts_them_on_the_action(self):
        check = {"severity": "warning", "category": "OnPage", "title": "Duplicate title"}
        page = {"url": "https://b.in/a", "status": 404, "title": "T", "issues": ["http4xx"]}
        job = {"codoseo": {**crawl(page), "checks": {"http4xx": check}}}
        (rec,) = mapping.recommendations(job)
        self.assertEqual(rec["evidence"]["pages"], 1)
        self.assertEqual(rec["evidence"]["values"][0]["value"], "404")


class RewritesCase(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://brand.in", email=OWNER, brand_name="Brand", organization=self.org, status="complete"
        )
        self.urls = ["https://brand.in/ads", "https://brand.in/health"]
        values = [{"url": u, "value": SHARED, "about": ""} for u in self.urls]
        self.rec = self.make_rec({"pages": 2, "field": "title", "values": values})

    def make_rec(self, evidence, run=None):
        return Recommendation.objects.create(
            analysis_run=run or self.run, title="t", pillar="content", category="content",
            priority="medium", description="d", action="a", evidence=evidence,
        )  # fmt: skip

    def plan(self, *texts):
        return RewritePlan(rewrites=[Rewrite(page=i, text=t) for i, t in enumerate(texts)])


class WriteForTests(RewritesCase):
    def test_writes_once_and_remembers(self):
        with mock.patch(ASK, return_value=self.plan(*GOOD)) as ask:
            first = page_rewrites.write_for(self.run, self.rec)
            self.rec.refresh_from_db()
            again = page_rewrites.write_for(self.run, self.rec)
        self.assertEqual(first, dict(zip(self.urls, GOOD, strict=True)))
        self.assertEqual((again, ask.call_count), (first, 1))
        self.assertEqual(self.rec.evidence["values"][0]["value"], SHARED)

    def test_drops_texts_that_repeat_or_do_not_fit_and_asks_only_for_those_later(self):
        with mock.patch(ASK, return_value=self.plan(GOOD[0], GOOD[0])):
            self.assertEqual(page_rewrites.write_for(self.run, self.rec), {self.urls[0]: GOOD[0]})
        with mock.patch(ASK, return_value=self.plan("x" * 61)) as ask:
            page_rewrites.write_for(self.run, self.rec)
        self.assertNotIn("/ads", ask.call_args.args[0])
        self.assertEqual(self.rec.evidence["rewrites"], {self.urls[0]: GOOD[0]})

    def test_says_why_when_nothing_can_be_written(self):
        cases = ({"pages": 1}, {"field": "status", "values": [{"url": "u"}]}, {"field": "title"})
        for evidence in cases:
            with self.subTest(evidence), self.assertRaises(page_rewrites.PageRewriteError):
                page_rewrites.write_for(self.run, self.make_rec(evidence))
        with mock.patch(ASK, return_value=None), self.assertRaises(page_rewrites.PageRewriteError):
            page_rewrites.write_for(self.run, self.rec)


class RewritesViewTests(RewritesCase):
    def post(self, rec_id, email=OWNER):
        url = reverse("analyzer:content-fix-rewrites", kwargs={"slug": self.run.slug, "rec_id": rec_id})
        with (
            mock.patch.dict("os.environ", {"SUBSCRIPTION_REQUIRED": "true"}),
            mock.patch(ASK, return_value=self.plan(*GOOD)) as ask,
            signed_in(email),
        ):
            response = self.client.post(url)
        return response, ask.call_count

    def test_is_a_paid_tool(self):
        response, asked = self.post(self.rec.pk)
        self.assertEqual((response.status_code, response.json()["code"], asked), (403, "feature_locked", 0))

    def test_with_a_plan_it_returns_the_new_titles(self):
        Subscription.objects.create(email=OWNER, plan="pro", status="active")
        response, _ = self.post(self.rec.pk)
        self.assertEqual(response.json(), {"rewrites": dict(zip(self.urls, GOOD, strict=True))})

    def test_another_account_and_another_brands_action_are_not_found(self):
        Subscription.objects.create(email=OWNER, plan="pro", status="active")
        other = AnalysisRun.objects.create(url="https://o.in", email="o@o.in", status="complete")
        self.assertEqual(self.post(self.rec.pk, email="stranger@x.in")[0].status_code, 404)
        self.assertEqual(self.post(self.make_rec(self.rec.evidence, run=other).pk)[0].status_code, 404)
