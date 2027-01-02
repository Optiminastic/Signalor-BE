"""Titles kept from the crawl, and new ones written once for the pages of a fix."""

from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.accounts.models import Subscription
from apps.analyzer.models import AnalysisRun, Recommendation
from apps.analyzer.services import page_meta, page_rewrites
from apps.analyzer.services.page_preview import PreviewError
from apps.analyzer.services.page_rewrites import PageCopy, PageCopyPlan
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


PAGE = """<html><head><title> Brand |  Market Research </title>
<meta name="Description" content="Short."><meta name="keywords" content="ads, testing"></head>
<body><h1>Ad <b>testing</b></h1><p>Hi.</p><p>We test ads with real buyers before you spend on media.</p></body></html>"""


def live(title=SHARED, description="d" * 120, heading="Ad testing for brands", keywords=""):
    return {"title": title, "description": description, "heading": heading, "keywords": keywords, "intro": ""}


class PageMetaTests(SimpleTestCase):
    def test_reads_what_the_page_says_about_itself(self):
        self.assertEqual(
            page_meta.parse(PAGE),
            {
                "title": "Brand | Market Research",
                "description": "Short.",
                "heading": "Ad testing",
                "keywords": "ads, testing",
                "intro": "We test ads with real buyers before you spend on media.",
            },
        )
        self.assertEqual(set(page_meta.parse("<p>x</p>").values()), {""})

    def test_says_what_is_wrong_with_each_text(self):
        pages = {"a": live(description="tiny"), "b": live(title=SHARED.upper(), heading=""), "c": None}
        found = page_meta.states(pages)
        self.assertEqual(
            found["a"], {"title": "shared", "description": "short", "heading": "good", "keywords": "missing"}
        )
        self.assertEqual((found["b"]["heading"], found["b"]["title"]), ("missing", "shared"))
        self.assertEqual(set(found["c"].values()), {"unread"})

    def test_a_page_that_cannot_be_opened_is_none(self):
        with mock.patch.object(page_meta, "fetch_html", side_effect=[PAGE, PreviewError("no")]) as fetch:
            read = page_meta.read_all(["https://b.in/a", "https://b.in/b"])
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual(sorted(p is None for p in read.values()), [False, True])


class RewritesCase(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://brand.in", email=OWNER, brand_name="Brand", organization=self.org, status="complete"
        )
        self.urls = ["https://brand.in/ads", "https://brand.in/health"]
        self.rec = self.make_rec()
        self.live = {url: live(heading=f"Our service at {url[-6:]}") for url in self.urls}
        reader = mock.patch.object(
            page_meta, "read_all", side_effect=lambda urls: {u: self.live[u] for u in urls}
        )
        reader.start()
        self.addCleanup(reader.stop)

    def make_rec(self, code="sa:title_duplicate", run=None, **over):
        fields = {"affected_pages": self.urls, "evidence": {"pages": 2}, **over}
        return Recommendation.objects.create(
            analysis_run=run or self.run, title="t", pillar="content", category="content",
            priority="medium", description="d", action="a", finding_code=code, **fields,
        )  # fmt: skip

    def plan(self, *titles, **fields):
        return PageCopyPlan(pages=[PageCopy(page=i, title=t, **fields) for i, t in enumerate(titles)])


class WriteForTests(RewritesCase):
    def new(self, pages):
        return [pages[u]["new"] for u in self.urls]

    def test_writes_once_and_remembers(self):
        plan = self.plan(*GOOD, keywords=["Ad Testing", "ad testing", "creative, research"])
        with mock.patch(ASK, return_value=plan) as ask:
            first = page_rewrites.write_for(self.run, self.rec)
            self.rec.refresh_from_db()
            again = page_rewrites.write_for(self.run, self.rec)
        words = "ad testing, creative research"
        self.assertEqual(self.new(first), [{"title": t, "keywords": words} for t in GOOD])
        self.assertEqual((again, ask.call_count), (first, 1))
        page = first[self.urls[0]]
        self.assertEqual((page["now"]["title"], page["state"]["title"]), (SHARED, "shared"))
        self.assertNotIn("intro", page["now"])

    def test_only_what_is_wrong_is_written_and_what_works_is_left(self):
        self.live[self.urls[1]] = live(title="Brand health tracking | Brand", description="")
        plan = self.plan(*GOOD, description="n" * 130, heading="A heading nobody asked for")
        with mock.patch(ASK, return_value=plan):
            first, second = self.new(page_rewrites.write_for(self.run, self.rec))
        self.assertEqual(set(first), {"title"})
        self.assertEqual(second["description"], "n" * 130)
        self.assertNotIn("heading", second)

    def test_the_text_the_action_is_about_follows_the_finding(self):
        for code, field in (
            ("sa:description_missing", "description"),
            ("sa:h1_multiple", "heading"),
            ("keyword_stuffing", "keywords"),
            ("sa:http4xx", None),
        ):
            with self.subTest(code):
                self.assertEqual(page_rewrites.lead_field(self.make_rec(code)), field)

    def test_drops_texts_that_repeat_or_do_not_fit_and_asks_only_for_those_later(self):
        with mock.patch(ASK, return_value=self.plan(GOOD[0], GOOD[0])):
            self.assertEqual(self.new(page_rewrites.write_for(self.run, self.rec)), [{"title": GOOD[0]}, {}])
        with mock.patch(ASK, return_value=self.plan("x" * 61)) as ask:
            pages = page_rewrites.write_for(self.run, self.rec)
        self.assertNotIn("/ads", ask.call_args.args[0])
        self.assertEqual(self.new(pages), [{"title": GOOD[0]}, {}])
        self.assertEqual(pages[self.urls[1]]["state"]["title"], "shared")

    def test_a_long_list_is_written_in_batches(self):
        urls = [f"https://brand.in/p{i}" for i in range(20)]
        self.live = {u: live() for u in urls}

        def answer(prompt, *_a, **_k):
            paths = [line.split("/p")[1] for line in prompt.splitlines() if line.startswith("[")]
            return self.plan(*(f"Service page number {n} | Brand" for n in paths))

        with mock.patch(ASK, side_effect=answer) as ask:
            pages = page_rewrites.write_for(self.run, self.make_rec(affected_pages=urls))
        self.assertEqual(ask.call_count, 3)
        self.assertEqual(pages[urls[19]]["new"]["title"], "Service page number 19 | Brand")

    def test_more_pages_than_one_round_are_finished_by_asking_again(self):
        urls = [f"https://brand.in/p{i}" for i in range(40)]
        self.live = {u: live() for u in urls}

        def answer(prompt, *_a, **_k):
            paths = [line.split("/p")[1] for line in prompt.splitlines() if line.startswith("[")]
            return self.plan(*("x" * 61 if n == "0" else f"Service page number {n} | Brand" for n in paths))

        rec = self.make_rec(affected_pages=urls)
        with mock.patch(ASK, side_effect=answer):
            first = page_rewrites.write_for(self.run, rec)
            every = page_rewrites.write_for(self.run, rec)
        self.assertEqual((len(first), set(every)), (page_rewrites.PAGES_PER_ROUND, set(urls)))
        # The one that never fits doesn't hold up the rest, and is still "shared" with them.
        self.assertEqual([u for u in urls if "title" not in every[u]["new"]], [urls[0]])
        self.assertEqual(every[urls[39]]["state"]["title"], "shared")

    def test_a_page_that_cannot_be_opened_uses_what_the_analysis_read(self):
        self.live = dict.fromkeys(self.urls)
        values = [{"url": self.urls[0], "value": "Ads", "about": "Ad testing"}]
        rec = self.make_rec(evidence={"field": "title", "values": values})
        with mock.patch(ASK, return_value=self.plan(*GOOD)):
            pages = page_rewrites.write_for(self.run, rec)
        known, unknown = (pages[u] for u in self.urls)
        self.assertEqual((known["now"]["title"], known["state"]["title"]), ("Ads", "short"))
        self.assertEqual((known["state"]["description"], unknown["state"]["title"]), ("unread", "unread"))

    def test_says_why_when_nothing_can_be_written(self):
        for rec in (self.make_rec("sa:http4xx"), self.make_rec(affected_pages=[])):
            with self.subTest(rec.finding_code), self.assertRaises(page_rewrites.PageRewriteError):
                page_rewrites.write_for(self.run, rec)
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
        body = response.json()
        self.assertEqual(body["rewrites"], dict(zip(self.urls, GOOD, strict=True)))
        self.assertEqual(body["pages"][self.urls[0]]["new"]["title"], GOOD[0])

    def test_another_account_and_another_brands_action_are_not_found(self):
        Subscription.objects.create(email=OWNER, plan="pro", status="active")
        other = AnalysisRun.objects.create(url="https://o.in", email="o@o.in", status="complete")
        self.assertEqual(self.post(self.rec.pk, email="stranger@x.in")[0].status_code, 404)
        self.assertEqual(self.post(self.make_rec(run=other).pk)[0].status_code, 404)
