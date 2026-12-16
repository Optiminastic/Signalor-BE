"""Agent-written page format: TL;DR, generated Contents, optional FAQs, prompts by volume,
the brand's author byline, and rewriting a draft in the new format.

Run: python manage.py test apps.analyzer.tests.test_content_page --settings=config.settings.test
"""

from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, ContentDraft
from apps.analyzer.services import content_drafts, content_page
from apps.growth_agent.services.execution.article import FaqItem, Section
from apps.organizations.models import BrandProfile, Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"


def article(
    n_sections=3,
    faq=True,
    intro="Choosing a boutique hotel near BKC comes down to location, rooms and how you like to stay. This guide walks through what Bandra House offers business travellers, what the rooms are like and how to book directly, so you can decide quickly and stay close to your meetings.",
):
    return content_page.PageDraft(
        title="Custom T-shirt printing",
        meta_description="m",
        answer="Most printers need 10 shirts minimum.",
        sections=[Section(heading=f"Part {i}", paragraphs=[f"Text {i}"]) for i in range(1, n_sections + 1)],
        faq=[FaqItem(question="Is there a minimum?", answer="Yes, 10.")] if faq else [],
        introduction=intro,
        primary_keyword="custom t-shirt printing",
        funnel=content_page.Funnel(awareness=20, evaluation=30, decision=50),
    )


class FunnelAndIntroTests(TestCase):
    def test_funnel_split_is_whole_percent_adding_to_100(self):
        split = content_page.funnel_split(content_page.Funnel(awareness=1, evaluation=1, decision=1))
        self.assertEqual(sum(split.values()), 100)
        self.assertEqual(
            content_page.funnel_split(content_page.Funnel(awareness=0, evaluation=0, decision=0)), {}
        )

    def test_intro_length_is_only_flagged_well_outside_40_to_50(self):
        self.assertIsNone(content_page.intro_issue(" ".join(["word"] * 45)))
        self.assertIsNone(content_page.intro_issue(" ".join(["word"] * 58)))
        self.assertEqual(content_page.intro_issue("one two"), "The introduction is 2 words; aim for 40-50.")


class PageFormatTests(TestCase):
    def test_tldr_then_contents_then_sections_then_faq(self):
        md = content_page.render_page(article(), include_faq=True)
        heads = [line for line in md.splitlines() if line.startswith("## ")]
        self.assertEqual(
            heads,
            [
                "## TL;DR",
                "## Introduction",
                "## Contents",
                "## Part 1",
                "## Part 2",
                "## Part 3",
                "## Frequently asked questions",
            ],
        )
        self.assertIn("- [Part 2](#part-2)", md)
        self.assertIn("- [Frequently asked questions](#frequently-asked-questions)", md)

    def test_short_pages_get_no_contents_and_faq_can_be_left_out(self):
        md = content_page.render_page(article(n_sections=1), include_faq=False)
        self.assertNotIn("## Contents", md)
        self.assertNotIn("Frequently asked", md)

    def test_faq_switch_removes_and_restores_the_section_and_its_contents_link(self):
        md = content_page.render_page(article(), include_faq=True)
        faq = content_page.faq_items(article().faq)
        off = content_page.set_faq(md, faq, include=False)
        self.assertNotIn("Frequently asked", off)
        on = content_page.set_faq(off, faq, include=True)
        self.assertTrue(on.rstrip().endswith("Yes, 10."))
        self.assertIn("(#frequently-asked-questions)", on)

    def test_contents_follow_edited_headings(self):
        md = content_page.render_page(article(), include_faq=False).replace(
            "## Part 2", "## Pricing, explained"
        )
        rebuilt = content_page.rebuild_contents(md)
        self.assertIn("- [Pricing, explained](#pricing-explained)", rebuilt)
        self.assertNotIn("(#part-2)", rebuilt)


class WriterRulesTests(TestCase):
    def test_prompts_sorted_by_volume_and_faq_choice_reach_the_writer(self):
        draft = ContentDraft(
            topic="T-shirt printing",
            prompts=[
                "old plain prompt",
                {"text": "min order", "volume": 900},
                {"text": "dtg vs screen", "volume": 40},
            ],
            include_faq=False,
        )
        topic = content_drafts.writer_topic(draft)
        self.assertLess(topic.index("min order (900 searches/mo)"), topic.index("dtg vs screen (40"))
        self.assertLess(topic.index("dtg vs screen"), topic.index("old plain prompt"))
        self.assertIn("Do not write any FAQs", topic)


class DraftApiTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="SCRN", url="https://scrn.example/", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete"
        )
        self.client = APIClient()
        self.base = f"/api/analyzer/runs/s/{self.run.slug}/content/drafts/"
        md = content_page.render_page(article(), include_faq=True)
        self.draft = ContentDraft.objects.create(
            organization=self.org,
            analysis_run=self.run,
            topic="t",
            status="ready",
            markdown=md,
            faq=content_page.faq_items(article().faq),
        )

    def detail(self):
        return self.client.get(f"{self.base}{self.draft.id}/", {"email": OWNER}).json()

    def test_author_comes_from_the_brand_profile_only(self):
        self.assertIsNone(self.detail()["author"])
        BrandProfile.objects.create(organization=self.org, author={"name": "Riya Shah", "bio": "Print lead"})
        self.assertEqual(self.detail()["author"], {"name": "Riya Shah", "bio": "Print lead"})

    def test_turning_faq_off_and_on_edits_the_page(self):
        url = f"{self.base}{self.draft.id}/"
        off = self.client.patch(url, {"email": OWNER, "include_faq": False}, format="json").json()
        self.assertNotIn("Frequently asked", off["markdown"])
        self.assertFalse(off["include_faq"])
        on = self.client.patch(url, {"email": OWNER, "include_faq": True}, format="json").json()
        self.assertIn("## Frequently asked questions", on["markdown"])

    def test_rewrite_needs_the_flag_and_the_owner(self):
        url = f"{self.base}{self.draft.id}/write/"
        with mock.patch.object(content_drafts, "start_generation") as start:
            plain = self.client.post(url, {"email": OWNER}, format="json")
            stranger = self.client.post(url, {"email": STRANGER, "rewrite": True}, format="json")
            ok = self.client.post(url, {"email": OWNER, "rewrite": True}, format="json")
        self.assertEqual((plain.status_code, stranger.status_code, ok.status_code), (409, 404, 202))
        start.assert_called_once_with(self.draft.id)


class AuthorProfileTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="SCRN", url="https://scrn.example/", owner_email=OWNER)
        BrandProfile.objects.create(organization=self.org)
        self.url = f"/api/organizations/{self.org.slug}/brand-profile/"
        self.client = APIClient()

    def test_owner_sets_the_author_and_bad_input_is_refused(self):
        res = self.client.patch(
            self.url, {"email": OWNER, "author": {"name": "  Riya  Shah ", "bio": "Lead"}}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        self.assertEqual(BrandProfile.objects.get().author, {"name": "Riya Shah", "bio": "Lead"})
        bad = self.client.patch(self.url, {"email": OWNER, "author": {"name": "x" * 200}}, format="json")
        self.assertEqual(bad.status_code, 400)
        stranger = self.client.patch(
            self.url, {"email": STRANGER, "author": {"name": "Mallory"}}, format="json"
        )
        self.assertEqual(stranger.status_code, 404)
        self.assertEqual(BrandProfile.objects.get().author["name"], "Riya Shah")
