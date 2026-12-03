"""
Social pages (Reddit, Quora): threads AI engines cite for the brand's prompts plus the
threads Google returns for them, merged per conversation. No network.

Run: python manage.py test apps.growth_agent.tests.test_community --settings=config.settings.test
"""

from datetime import timedelta
from unittest import mock

from django.test import SimpleTestCase
from django.utils import timezone

from apps.analyzer.models import AnalysisRun, Competitor, PromptCitation, PromptResult, PromptTrack
from apps.visibility.pipeline import reddit_check

from ..models import PromptPresence
from ..services.community import report, threads
from ..services.prompt_presence import search
from ..services.rank_tracking.rules import week_of
from .test_api import OTHER_EMAIL, PRO_EMAIL
from .test_execution_flow import ExecutionTestCase

THREAD = "https://www.reddit.com/r/3Dprinting/comments/abc123/best_printer_for_beginners/"
QUESTION = "https://www.quora.com/What-is-the-best-3D-printer-for-beginners"


class ThreadKeyTests(SimpleTestCase):
    def test_every_spelling_of_a_reddit_post_is_one_thread(self):
        spellings = [
            THREAD,
            "https://old.reddit.com/r/3Dprinting/comments/ABC123/best_printer_for_beginners/?utm_source=x",
            "https://reddit.com/r/3Dprinting/comments/abc123/",
        ]
        refs = {threads.ref("reddit", url) for url in spellings}
        self.assertEqual(len(refs), 1)
        only = refs.pop()
        self.assertEqual((only.key, only.community), ("reddit:abc123", "r/3Dprinting"))

    def test_a_quora_answer_folds_into_its_question(self):
        answer = f"{QUESTION}/answer/Jane-Doe"
        self.assertEqual(threads.ref("quora", answer).key, threads.ref("quora", QUESTION).key)
        self.assertEqual(threads.ref("quora", answer).url, QUESTION)

    def test_pages_that_are_not_conversations_are_dropped(self):
        for platform, url in (
            ("reddit", "https://www.reddit.com/r/3Dprinting/"),
            ("reddit", "https://www.reddit.com/user/someone/"),
            ("quora", "https://www.quora.com/profile/Jane-Doe"),
            ("quora", "https://www.quora.com/topic/3D-Printing"),
            ("quora", "https://makers.quora.com/Some-space-post"),
        ):
            with self.subTest(url=url):
                self.assertIsNone(threads.ref(platform, url))

    def test_titles_lose_the_site_suffix_and_questions_are_spotted(self):
        self.assertEqual(threads.clean_title("Best printer? : r/3Dprinting"), "Best printer?")
        self.assertEqual(threads.clean_title("Resin or filament - Reddit"), "Resin or filament")
        self.assertTrue(threads.is_question("reddit", "Which printer should I buy : r/3Dprinting"))
        self.assertFalse(threads.is_question("reddit", "My first print came out great"))
        self.assertTrue(threads.is_question("quora", "Anything at all"))

    def test_names_match_whole_words_only(self):
        self.assertEqual(threads.names_in("Is Pro Brand worth it?", ["Pro Brand", "Brand X"]), ["Pro Brand"])
        self.assertEqual(threads.names_in("Probrandish tips", ["Pro Brand"]), [])
        self.assertEqual(threads.names_in("hp is fine", ["hp"]), [])  # too short to match safely

    def test_citation_domains_include_subdomains(self):
        self.assertTrue(threads.on_platform("reddit", "old.reddit.com"))
        self.assertTrue(threads.on_platform("quora", "es.quora.com"))
        self.assertFalse(threads.on_platform("reddit", "notreddit.com"))

    def test_prompt_search_keeps_quora_questions(self):
        rows = search.read(
            "quora",
            [
                {"link": QUESTION, "title": "Q", "position": 1},
                {"link": "https://www.quora.com/topic/3D-Printing", "title": "T", "position": 2},
            ],
        )
        self.assertEqual([r.url for r in rows], [QUESTION])


class CommunityTestCase(ExecutionTestCase):
    def setUp(self):
        super().setUp()
        run = AnalysisRun.objects.create(
            organization=self.pro_org,
            url=self.pro_org.url,
            email=PRO_EMAIL,
            status=AnalysisRun.Status.COMPLETE,
        )
        Competitor.objects.create(analysis_run=run, name="Rival Prints", url="https://rival.example")
        self.beginners = PromptTrack.objects.create(
            analysis_run=run, prompt_text="best 3d printer for beginners"
        )
        self.resin = PromptTrack.objects.create(analysis_run=run, prompt_text="resin vs filament printing")
        self.cite(self.beginners, "chatgpt", THREAD, "Best printer for beginners? : r/3Dprinting")
        self.cite(self.beginners, "perplexity", THREAD.replace("www.", "old."), "Best printer for beginners?")
        self.cite(
            self.resin,
            "chatgpt",
            "https://www.reddit.com/r/resinprinting/comments/zz9/pro_brand_review/",
            "Pro Brand review after 6 months",
            snippet="I switched from Rival Prints to Pro Brand.",
        )
        self.cite(self.beginners, "gemini", QUESTION, "What is the best 3D printer for beginners? - Quora")
        self.cite(self.beginners, "chatgpt", "https://blog.example/printers", "Not a forum")
        week = week_of(timezone.localdate())
        PromptPresence.objects.create(
            program=self.program,
            week=week,
            prompt=self.beginners.prompt_text,
            platform="reddit",
            url=f"{THREAD}?utm_source=google",
            title="Best printer for beginners? : r/3Dprinting",
            position=2,
        )
        PromptPresence.objects.create(
            program=self.program,
            week=week,
            prompt=self.resin.prompt_text,
            platform="reddit",
            url="https://www.reddit.com/r/3Dprinting/comments/qq1/how_do_i_fix_stringing/",
            title="How do I fix stringing?",
            position=4,
        )
        PromptPresence.objects.create(  # an older week is ignored
            program=self.program,
            week=week - timedelta(days=7),
            prompt=self.resin.prompt_text,
            platform="reddit",
            url="https://www.reddit.com/r/old/comments/old1/stale/",
            title="Stale",
            position=1,
        )
        self.base = f"/api/growth/programs/{self.pro_org.slug}/community/"

    @staticmethod
    def cite(track, engine, url, title, snippet=""):
        result = PromptResult.objects.create(prompt_track=track, engine=engine)
        PromptCitation.objects.create(
            prompt_result=result,
            url=url,
            domain=url.split("/")[2].removeprefix("www."),
            title=title,
            snippet=snippet,
        )


class ReportTests(CommunityTestCase):
    def test_cited_and_discussed_spellings_merge_into_one_thread(self):
        data = report.report(self.pro_org, "reddit", self.program)
        top = data["threads"][0]
        self.assertEqual(top["url"], "https://www.reddit.com/r/3Dprinting/comments/abc123/")
        self.assertEqual(top["engines"], ["ChatGPT", "Perplexity"])
        self.assertEqual(top["cited_for"], ["best 3d printer for beginners"])
        self.assertEqual(top["discussed_for"], ["best 3d printer for beginners"])
        self.assertEqual(top["title"], "Best printer for beginners?")
        self.assertEqual(
            len(data["threads"]), 3
        )  # merged thread, review thread, stringing thread; stale week ignored

    def test_summary_counts_are_computed_not_estimated(self):
        data = report.report(self.pro_org, "reddit", self.program)
        self.assertEqual(
            data["summary"],
            {
                "cited_threads": 2,
                "discussed_threads": 2,
                "brand_threads": 1,
                "competitor_threads": 1,
                "communities": 2,
            },
        )
        self.assertFalse(data["engagement_available"])

    def test_communities_and_share_of_voice(self):
        data = report.report(self.pro_org, "reddit", self.program)
        self.assertEqual(data["communities"][0], {"name": "r/3Dprinting", "threads": 2, "cited": 1})
        voices = {v["name"]: v["threads"] for v in data["share_of_voice"]}
        self.assertEqual(voices, {"Pro Brand": 1, "Rival Prints": 1})

    def test_opportunities_are_questions_where_the_brand_is_missing(self):
        data = report.report(self.pro_org, "reddit", self.program)
        titles = [r["title"] for r in data["opportunities"]]
        self.assertEqual(titles, ["Best printer for beginners?", "How do I fix stringing?"])
        self.assertNotIn("Pro Brand review after 6 months", titles)

    def test_quora_report_only_has_quora_questions(self):
        data = report.report(self.pro_org, "quora", self.program)
        self.assertEqual([r["url"] for r in data["threads"]], [QUESTION])
        self.assertEqual(data["threads"][0]["engines"], ["Gemini"])
        self.assertEqual(data["communities"], [])

    def test_deleted_prompts_drop_their_citations(self):
        PromptTrack.objects.filter(pk=self.resin.pk).update(deleted_at=timezone.now())
        urls = [
            r["url"] for r in report.report(self.pro_org, "reddit", self.program)["threads"] if r["engines"]
        ]
        self.assertEqual(urls, ["https://www.reddit.com/r/3Dprinting/comments/abc123/"])

    def test_no_data_yet_is_an_empty_report_not_an_error(self):
        PromptCitation.objects.all().delete()
        PromptPresence.objects.all().delete()
        data = report.report(self.pro_org, "reddit", self.program)
        self.assertEqual((data["threads"], data["summary"]["cited_threads"]), ([], 0))


class ApiTests(CommunityTestCase):
    def test_owner_reads_each_platform(self):
        for platform in ("reddit", "quora"):
            with self.subTest(platform=platform):
                response = self.signed("GET", f"{self.base}{platform}/", PRO_EMAIL)
                self.assertEqual((response.status_code, response.json()["platform"]), (200, platform))

    def test_unknown_platform_is_not_found(self):
        self.assertEqual(self.signed("GET", f"{self.base}myspace/", PRO_EMAIL).status_code, 404)

    def test_another_brands_owner_gets_nothing(self):
        self.assertIn(self.signed("GET", f"{self.base}reddit/", OTHER_EMAIL).status_code, (403, 404))

    def test_works_without_agent_mode_from_the_analysis_alone(self):
        self.program.delete()  # also removes its weekly search rows
        response = self.signed("GET", f"{self.base}reddit/", PRO_EMAIL)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertFalse(data["agent_mode"])
        self.assertEqual((data["checked_at"], data["checking"]), (None, False))
        self.assertEqual(data["summary"]["cited_threads"], 2)  # AI-cited threads still show
        self.assertEqual(data["summary"]["discussed_threads"], 0)  # Google search needs Agent mode
        self.assertEqual(data["tracked_prompts"], 2)

    def test_without_agent_mode_another_owner_still_gets_nothing(self):
        self.program.delete()
        self.assertIn(self.signed("GET", f"{self.base}reddit/", OTHER_EMAIL).status_code, (403, 404))

    def test_agent_mode_is_reported_when_on(self):
        self.assertTrue(self.signed("GET", f"{self.base}reddit/", PRO_EMAIL).json()["agent_mode"])


class RedditCheckTests(SimpleTestCase):
    def test_no_source_means_unavailable_not_an_estimate(self):
        with (
            mock.patch.object(reddit_check, "_check_via_perplexity", return_value=None),
            mock.patch.object(reddit_check, "_check_via_direct_api", return_value=None),
        ):
            score, details = reddit_check.check_reddit("Pro Brand")
        self.assertEqual((score, details["method"], details["total_mentions"]), (0.0, "unavailable", 0))
