"""Competitors named in the brand's own AI answers (a second grounded source)."""

from unittest import mock

from django.test import TestCase

from apps.analyzer.models import AnalysisRun, Competitor, PromptCitation, PromptResult, PromptTrack
from apps.analyzer.pipeline import competitors_from_answers as cfa


class AnswerCompetitorTests(TestCase):
    def setUp(self):
        self.run = AnalysisRun.objects.create(url="https://brand.in", email="o@b.co", brand_name="Brand")
        track = PromptTrack.objects.create(analysis_run=self.run, prompt_text="best 3d printing store india")
        self.results = [
            PromptResult.objects.create(prompt_track=track, engine=e, response_text="x")
            for e in ("chatgpt", "claude", "gemini")
        ]

    def cite(self, domain, times, is_brand=False, title=""):
        for result in self.results[:times]:
            PromptCitation.objects.create(
                prompt_result=result, url=f"https://{domain}/p", domain=domain, title=title, is_brand=is_brand
            )

    def candidates(self, existing=()):
        return [c["domain"] for c in cfa.answer_candidates(self.run, "brand.in", set(existing))]

    def test_candidates_skip_brand_platforms_one_offs_and_existing(self):
        self.cite("rival.in", 3, title="Rival 3D prints")
        self.cite("other.in", 2)
        self.cite("brand.in", 3, is_brand=True)
        self.cite("amazon.in", 3)
        self.cite("reddit.com", 3)
        self.cite("wikipedia.org", 3)
        self.cite("once.in", 1)
        self.assertEqual(self.candidates(), ["rival.in", "other.in"])
        self.assertEqual(self.candidates(existing={"rival.in"}), ["other.in"])

    def test_a_social_network_keeps_social_rivals(self):
        """x.com's rivals are social networks; they must not be filtered out as 'social'."""
        self.run.url = "https://x.com"
        self.run.save()
        self.cite("reddit.com", 3)
        self.cite("threads.net", 2)
        self.cite("bbc.com", 3)  # news is still not a rival of a social network
        found = [c["domain"] for c in cfa.answer_candidates(self.run, "x.com", set())]
        self.assertEqual(found, ["reddit.com", "threads.net"])

    def test_the_model_can_only_pick_from_candidates(self):
        cands = [{"domain": "rival.in", "citations": 3, "titles": []}]
        reply = '[{"domain": "rival.in", "name": "Rival"}, {"domain": "invented.com", "name": "Made up"}]'
        with mock.patch("core.llm.client.ask_llm", return_value=reply):
            picked = cfa.select_rivals(cfa.Brand("Brand", "brand.in"), cands, 5)
        self.assertEqual([p["domain"] for p in picked], ["rival.in"])

    def test_no_candidates_means_no_model_call(self):
        with mock.patch("core.llm.client.ask_llm") as ask:
            self.assertEqual(cfa.select_rivals(cfa.Brand("Brand", "brand.in"), [], 5), [])
        ask.assert_not_called()

    def test_tops_up_to_five_and_records_the_source(self):
        for i in range(4):
            Competitor.objects.create(analysis_run=self.run, name=f"S{i}", url=f"https://s{i}.in")
        self.cite("rival.in", 3)
        self.cite("other.in", 3)
        reply = '[{"domain": "rival.in", "name": "Rival"}, {"domain": "other.in", "name": "Other"}]'
        with mock.patch("core.llm.client.ask_llm", return_value=reply):
            added = cfa.add_from_answers(self.run, "Brand")
        self.assertEqual(added, 1)  # only one slot left
        new = Competitor.objects.get(analysis_run=self.run, discovery_source="ai_answers")
        self.assertEqual((new.name, new.url), ("Rival", "https://rival.in"))

    def test_a_full_list_is_left_alone(self):
        for i in range(5):
            Competitor.objects.create(analysis_run=self.run, name=f"S{i}", url=f"https://s{i}.in")
        with mock.patch("core.llm.client.ask_llm") as ask:
            self.assertEqual(cfa.add_from_answers(self.run, "Brand"), 0)
        ask.assert_not_called()

    def test_the_prompt_says_what_the_brand_does_and_excludes_tools_built_on_it(self):
        """run 10 (x.com): without this the model picked Hootsuite-style tools for X as its rivals."""
        brand = cfa.Brand("X", "x.com", "X - the everything app for news and conversation")
        prompt = cfa._prompt(brand, [{"domain": "reddit.com", "citations": 3, "titles": []}], 5)
        self.assertIn("What the brand does: X - the everything app", prompt)
        self.assertIn("built on top of the brand's platform", prompt)

    def test_brand_about_reads_title_and_meta_description(self):
        from bs4 import BeautifulSoup

        home = mock.Mock(
            soup=BeautifulSoup(
                '<title>Acme</title><meta name="description" content="3D printed decor">', "html.parser"
            )
        )
        self.assertEqual(cfa.brand_about(home), "Acme - 3D printed decor")
        self.assertEqual(cfa.brand_about(mock.Mock(soup=None)), "")


class DiscoverySourceColumnTests(TestCase):
    def test_the_database_supplies_the_default_for_older_code(self):
        """Run 11 (2026-12-01): a worker on pre-0072 code lost every competitor on NOT NULL."""
        from django.db import connection

        field = Competitor._meta.get_field("discovery_source")
        self.assertEqual(
            field.db_default.value if hasattr(field.db_default, "value") else field.db_default, "search"
        )
        run = AnalysisRun.objects.create(url="https://brand.in", email="o@b.co")
        with connection.cursor() as cur:  # an insert that does not know the column, like old code
            cols = [
                f.column
                for f in Competitor._meta.concrete_fields
                if f.column not in ("id", "discovery_source") and not f.null
            ]
            values = {c: "" for c in cols}
            values["analysis_run_id"] = run.pk
            values["scored"] = False
            names = ", ".join(cols)
            marks = ", ".join(["%s"] * len(cols))
            cur.execute(
                f"INSERT INTO analyzer_competitor ({names}) VALUES ({marks})", [values[c] for c in cols]
            )
        self.assertEqual(Competitor.objects.get(analysis_run=run).discovery_source, "search")
