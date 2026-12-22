from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from apps.analyzer.models import AnalysisRun, PromptCitation, PromptResult, PromptTrack
from apps.analyzer.services import reference_pages as rp
from apps.analyzer.services.page_sections import parse_sections
from apps.organizations.models import Organization

SVC = "apps.analyzer.services.reference_pages"
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
REF_HTML = """<html><head><script type="application/ld+json">{"@type":"FAQPage"}</script></head><body>
<h1>Name plank gifts</h1><h2>How long does delivery take?</h2><p>x</p><h2>Sizes</h2>
<table><tr><td>a</td></tr></table><ul><li>a</li><li>b</li><li>c</li></ul></body></html>"""
OUR_PAGE = "<html><body><main><h1>Name planks</h1><p>Wooden name planks for couples.</p></main></body></html>"


class OutlineTests(SimpleTestCase):
    def test_outline_keeps_structure_only(self):
        out = rp.outline(REF_HTML)
        self.assertEqual(out["questions"], ["How long does delivery take?"])
        self.assertTrue(out["faq"])
        self.assertEqual((out["tables"], out["lists"]), (1, 1))
        self.assertEqual(out["schema"], ["FAQPage"])

    def test_prompts_closest_to_the_page_come_first(self):
        prompts = ["best laptop bags", "personalised name plank gifts for couples", "cheap shoes"]
        self.assertEqual(rp.relevant_prompts(prompts, "Wooden name planks for couples")[0], prompts[1])

    def test_reference_numbers_become_site_names(self):
        refs = [{"domain": "a.example"}, {"domain": "b.example"}]
        self.assertEqual(
            rp.named("References 1 and 2 list sizes.", refs), "a.example and b.example list sizes."
        )
        self.assertEqual(rp.named("Reference 2 does.", refs), "b.example does.")

    def test_ideas_without_a_backing_reference_are_dropped(self):
        refs = [{"domain": "a.example"}, {"domain": "b.example"}]
        ideas = rp.Ideas(
            ideas=[
                rp.Idea(
                    kind="faq", title="FAQ", where="After section 1", why="2 of 2 do it", evidence=[1, 2]
                ),
                rp.Idea(kind="table", title="Table", where="x", why="y", evidence=[7]),
            ]
        )
        out = rp._clean(ideas, refs)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["evidence"], ["a.example", "b.example"])


@override_settings(CACHES=LOCMEM, SITE_AUDIT_URL="")
class ReferenceIdeasTests(TestCase):
    def setUp(self):
        org = Organization.objects.create(
            name="Plank Co", owner_email="o@x.example", url="https://plank.example"
        )
        self.run = AnalysisRun.objects.create(
            organization=org, url="https://plank.example/", email="o@x.example"
        )
        track = PromptTrack.objects.create(analysis_run=self.run, prompt_text="name plank gifts for couples")
        result = PromptResult.objects.create(prompt_track=track, engine="chatgpt")
        for url in (
            "https://rival.example/planks",
            "https://rival.example/other",
            "https://www.reddit.com/r/x",
        ):
            PromptCitation.objects.create(prompt_result=result, url=url, domain="")
        PromptCitation.objects.create(
            prompt_result=result, url="https://plank.example/", domain="", is_brand=True
        )
        self.context = {"brand": "Plank Co", "url": "https://plank.example/", "prompts": [track.prompt_text]}
        self.sections = parse_sections(OUR_PAGE)[1]

    def test_cited_pages_skip_the_brand_forums_and_repeat_sites(self):
        pages = rp.cited_pages(self.run, ["name plank gifts for couples"])
        self.assertEqual([p["domain"] for p in pages], ["rival.example"])

    def test_ideas_come_from_the_cited_pages_outlines(self):
        idea = rp.Idea(
            kind="faq", title="FAQ: delivery", where="After section 1", why="It does", evidence=[1]
        )
        with (
            mock.patch(f"{SVC}.page_enhancer._fetch_html", return_value=REF_HTML.encode()),
            mock.patch(f"{SVC}.ask_structured", return_value=rp.Ideas(ideas=[idea])) as ask,
        ):
            out = rp.reference_ideas(self.run, self.context, self.sections)
        self.assertEqual(out["pages"][0]["domain"], "rival.example")
        self.assertEqual(out["ideas"][0]["evidence"], ["rival.example"])
        self.assertIn("How long does delivery take?", ask.call_args.args[0])

    def test_a_failure_never_breaks_the_scan(self):
        with mock.patch(f"{SVC}.cited_pages", side_effect=RuntimeError("db down")):
            out = rp.reference_ideas(self.run, self.context, self.sections)
        self.assertEqual(out, {"prompts": [], "pages": [], "ideas": []})
