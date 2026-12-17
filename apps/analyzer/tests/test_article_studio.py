"""Article templates and articles written from them: access, settings, rendering, the writer.

Run: python manage.py test apps.analyzer.tests.test_article_studio --settings=config.settings.test
"""

from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, ArticleTemplate, ContentDraft
from apps.analyzer.services import article_jobs, article_writer, content_drafts
from apps.analyzer.services.article_render import (
    RenderOptions,
    StudioDraft,
    StudioSection,
    Table,
    keep_allowed_links,
    render_article,
)
from apps.analyzer.services.article_settings import SettingsError, merge, parse_settings
from apps.analyzer.services.content_page import Funnel
from apps.growth_agent.services.execution.article import FaqItem
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"
START = "apps.analyzer.services.content_drafts.start_generation"


def _studio(**over) -> StudioDraft:
    body = " ".join(["Bandra House plans quiet private dinners for small groups near the sea."] * 12)
    data = {
        "title": "Private dining in Bandra",
        "meta_description": "How to plan a private dinner in Bandra.",
        "answer": "Book a private room a week ahead and agree the menu early.",
        "introduction": " ".join(["word"] * 45),
        "primary_keyword": "private dining bandra",
        "funnel": Funnel(awareness=50, evaluation=30, decision=20),
        "key_takeaways": ["Book early", "Agree the menu"],
        "conclusion": "Plan early and see [our rooms](https://bandra.example/rooms).",
        "sections": [
            StudioSection(heading=f"Section {i}", paragraphs=[body], bullets=["One", "Two"]) for i in range(4)
        ],
        "faq": [FaqItem(question="How early?", answer="A week; see [x](https://evil.example/)")],
    }
    data.update(over)
    return StudioDraft(**data)


class SettingsTests(TestCase):
    def test_empty_means_defaults(self):
        s = parse_settings({})
        self.assertEqual(s.content.length, "medium")
        self.assertTrue(s.structure.faqs)

    def test_unknown_key_is_rejected(self):
        with self.assertRaises(SettingsError):
            parse_settings({"content": {"lenght": "long"}})

    def test_private_link_is_rejected(self):
        with self.assertRaises(SettingsError) as ctx:
            parse_settings({"linking": {"required_links": [{"url": "http://127.0.0.1/admin"}]}})
        self.assertIn("not a public web address", str(ctx.exception))

    def test_unknown_language_is_rejected(self):
        with self.assertRaises(SettingsError):
            parse_settings({"translate": {"languages": ["xx"]}})

    def test_merge_keeps_template_values_not_overridden(self):
        merged = merge({"content": {"tone": "friendly", "length": "long"}}, {"content": {"length": "short"}})
        self.assertEqual(merged["content"], {"tone": "friendly", "length": "short"})


class RenderTests(TestCase):
    def opts(self, **over) -> RenderOptions:
        base = {"allowed_links": {"https://bandra.example/rooms"}}
        base.update(over)
        return RenderOptions(**base)

    def test_layout_order(self):
        md = render_article(_studio(), self.opts())
        order = [
            "## TL;DR",
            "## Introduction",
            "## Key takeaways",
            "## Contents",
            "## Section 0",
            "## Conclusion",
            "## Frequently asked questions",
        ]
        positions = [md.index(h) for h in order]
        self.assertEqual(positions, sorted(positions))

    def test_only_allowed_links_survive(self):
        md = render_article(_studio(), self.opts())
        self.assertIn("[our rooms](https://bandra.example/rooms)", md)
        self.assertNotIn("evil.example", md)
        self.assertEqual(keep_allowed_links("go [here](https://made-up.example/x)", set()), "go here")

    def test_switched_off_parts_are_left_out(self):
        md = render_article(
            _studio(), self.opts(key_takeaways=False, conclusion=False, faqs=False, lists=False)
        )
        for gone in ("Key takeaways", "## Conclusion", "Frequently asked", "\n- One"):
            self.assertNotIn(gone, md)

    def test_table_quote_video_cta_and_missing_required_link(self):
        section = StudioSection(
            heading="Compare",
            paragraphs=["Text."],
            quote="Tip: book early.",
            table=Table(columns=["Room", "Seats"], rows=[["Sea", "10"], ["Garden", "20"]]),
        )
        md = render_article(
            _studio(sections=[section]),
            self.opts(
                cta_url="https://bandra.example/book",
                cta_text="Book a table",
                required_links=[("https://partner.example/guide", "Partner guide")],
                video={"id": "abcdefghijk", "title": "Dining tour"},
            ),
        )
        self.assertIn("| Room | Seats |", md)
        self.assertIn("> Tip: book early.", md)
        self.assertIn("https://www.youtube.com/watch?v=abcdefghijk", md)
        self.assertIn("[Book a table](https://bandra.example/book)", md)
        self.assertIn("- [Partner guide](https://partner.example/guide)", md)

    def test_labels_follow_the_language(self):
        md = render_article(_studio(), self.opts(language="es"))
        self.assertIn("## Introducción", md)
        self.assertIn("## Preguntas frecuentes", md)


class TemplateApiTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete"
        )
        self.client = APIClient()
        self.base = f"/api/analyzer/runs/s/{self.run.slug}/content/templates/"

    def test_owner_creates_lists_edits_and_deletes(self):
        res = self.client.post(
            self.base,
            {"email": OWNER, "name": "Local SEO", "settings": {"content": {"tone": "friendly"}}},
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        tid = res.json()["id"]
        self.assertEqual(res.json()["settings"]["content"]["tone"], "friendly")
        listed = self.client.get(self.base, {"email": OWNER}).json()
        self.assertEqual([t["name"] for t in listed["templates"]], ["Local SEO"])
        self.assertIn("structure", listed["defaults"])
        res = self.client.patch(f"{self.base}{tid}/", {"email": OWNER, "name": "Local"}, format="json")
        self.assertEqual(res.json()["name"], "Local")
        self.assertEqual(self.client.delete(f"{self.base}{tid}/?email={OWNER}").status_code, 204)
        self.assertFalse(ArticleTemplate.objects.exists())

    def test_bad_settings_and_duplicate_name(self):
        bad = self.client.post(
            self.base,
            {"email": OWNER, "name": "X", "settings": {"content": {"length": "huge"}}},
            format="json",
        )
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json()["code"], "bad_settings")
        ArticleTemplate.objects.create(organization=self.org, name="X")
        dup = self.client.post(self.base, {"email": OWNER, "name": "X"}, format="json")
        self.assertEqual(dup.json()["code"], "duplicate_name")

    def test_another_account_cannot_see_or_change_templates(self):
        template = ArticleTemplate.objects.create(organization=self.org, name="Mine")
        self.assertEqual(self.client.get(self.base, {"email": STRANGER}).status_code, 404)
        res = self.client.post(self.base, {"email": STRANGER, "name": "Theirs"}, format="json")
        self.assertEqual(res.status_code, 404)
        res = self.client.delete(f"{self.base}{template.id}/?email={STRANGER}")
        self.assertEqual(res.status_code, 404)
        self.assertTrue(ArticleTemplate.objects.filter(pk=template.id).exists())

    def test_template_of_another_brand_is_not_found(self):
        other = Organization.objects.create(name="Other", url="https://other.example/", owner_email=OWNER)
        foreign = ArticleTemplate.objects.create(organization=other, name="Foreign")
        res = self.client.patch(
            f"{self.base}{foreign.id}/", {"email": OWNER, "name": "Mine now"}, format="json"
        )
        self.assertEqual(res.status_code, 404)


class ArticleCreateTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete"
        )
        self.client = APIClient()
        self.base = f"/api/analyzer/runs/s/{self.run.slug}/content/drafts/"

    def create(self, **body):
        with mock.patch(START) as start:
            res = self.client.post(
                self.base, {"email": OWNER, "topic": "Private dining", **body}, format="json"
            )
        return res, start

    def test_template_plus_changes_are_copied_onto_the_article(self):
        template = ArticleTemplate.objects.create(
            organization=self.org, name="Long", settings={"content": {"length": "long", "tone": "friendly"}}
        )
        res, start = self.create(
            template_id=template.id,
            settings={"content": {"tone": "playful"}},
            keyword="private dining bandra",
        )
        self.assertEqual(res.status_code, 202)
        draft = ContentDraft.objects.get()
        self.assertEqual(draft.settings["content"]["length"], "long")
        self.assertEqual(draft.settings["content"]["tone"], "playful")
        self.assertEqual(draft.keyword, "private dining bandra")
        self.assertEqual(draft.template, template)
        self.assertTrue(res.json()["is_article"])
        start.assert_called_once_with(draft.id)

    def test_plain_topic_stays_a_plain_draft(self):
        self.create()
        self.assertEqual(ContentDraft.objects.get().settings, {})

    def test_foreign_template_and_bad_settings_are_refused(self):
        other = Organization.objects.create(name="Other", url="https://other.example/", owner_email=STRANGER)
        foreign = ArticleTemplate.objects.create(organization=other, name="Theirs")
        res, start = self.create(template_id=foreign.id)
        self.assertEqual(res.status_code, 404)
        res, start = self.create(settings={"images": {"in_article": 9}})
        self.assertEqual(res.status_code, 400)
        start.assert_not_called()
        self.assertFalse(ContentDraft.objects.exists())


class WriterTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete"
        )

    def draft(self, settings) -> ContentDraft:
        return ContentDraft.objects.create(
            organization=self.org, analysis_run=self.run, topic="Private dining", settings=settings
        )

    def run_writer(self, draft, article, *, fact_ok=True, pages=None, reachable=False):
        verdict = mock.Mock(issues=() if fact_ok else ("Invented award",))
        with (
            mock.patch.object(article_writer, "ask_structured", return_value=article),
            mock.patch.object(article_writer, "knowledge_for", return_value="facts"),
            mock.patch.object(article_writer, "internal_pages", return_value=pages or []),
            mock.patch.object(article_writer, "reachable", return_value=reachable),
            mock.patch.object(article_writer, "fact_check_text", return_value=verdict),
            mock.patch("apps.analyzer.services.content_calendar.keyword_metrics", return_value=(900, 30)),
            mock.patch(START),
        ):
            content_drafts.generate_draft(draft.id)
        draft.refresh_from_db()
        return draft

    def test_article_is_written_checked_and_stored(self):
        draft = self.run_writer(
            self.draft(parse_settings({}).model_dump()), _studio(), pages=["https://bandra.example/rooms"]
        )
        self.assertEqual(draft.status, ContentDraft.Status.READY)
        self.assertTrue(draft.check_passed, draft.check_issues)
        self.assertIn("[our rooms](https://bandra.example/rooms)", draft.markdown)
        self.assertEqual(draft.keyword, "private dining bandra")
        self.assertEqual((draft.search_volume, draft.keyword_difficulty), (900, 30))
        self.assertEqual(draft.funnel, {"awareness": 50, "evaluation": 30, "decision": 20})
        self.assertIn("https://bandra.example/rooms", draft.extras["links"])

    def test_long_meta_is_cut_and_a_missing_brand_is_asked_for_again(self):
        long_meta = "Plan a quiet private dinner by the sea. " * 6
        nameless = _studio(
            meta_description=long_meta,
            sections=[
                StudioSection(heading=f"S{i}", paragraphs=[" ".join(["Quiet dinners by the sea."] * 20)])
                for i in range(4)
            ],
        )
        named = _studio(meta_description=long_meta)
        draft = self.draft(parse_settings({}).model_dump())
        with (
            mock.patch.object(article_writer, "ask_structured", side_effect=[nameless, named]) as ask,
            mock.patch.object(article_writer, "knowledge_for", return_value="facts"),
            mock.patch.object(article_writer, "internal_pages", return_value=[]),
        ):
            written = article_writer.write(draft)
        self.assertEqual(ask.call_count, 2)
        self.assertIn("never named Bandra House", ask.call_args_list[1].args[0])
        self.assertIn("Bandra House", written.markdown)
        self.assertLessEqual(len(written.article.meta_description), 160)
        self.assertTrue(written.article.meta_description.endswith("."))

    def test_fit_meta_keeps_short_text_and_cuts_at_a_word(self):
        self.assertEqual(article_writer.fit_meta("Short one."), "Short one.")
        cut = article_writer.fit_meta("word " * 60)
        self.assertLessEqual(len(cut), 160)
        self.assertTrue(cut.endswith("word."))

    def test_unchecked_outside_link_is_dropped(self):
        article = _studio(conclusion="See [a study](https://made-up.example/study).")
        draft = self.run_writer(self.draft({"structure": {"conclusion": True}}), article, reachable=False)
        self.assertNotIn("made-up.example", draft.markdown)
        self.assertIn("See a study.", draft.markdown)

    def test_failed_fact_check_is_kept_with_its_reasons(self):
        draft = self.run_writer(self.draft({"content": {"tone": "friendly"}}), _studio(), fact_ok=False)
        self.assertEqual(draft.status, ContentDraft.Status.READY)
        self.assertFalse(draft.check_passed)
        self.assertIn("Invented award", draft.check_issues)

    def test_empty_writer_fails_the_article(self):
        draft = self.run_writer(self.draft({"content": {"tone": "friendly"}}), None)
        self.assertEqual(draft.status, ContentDraft.Status.FAILED)

    def test_prompt_carries_the_settings(self):
        s = parse_settings(
            {
                "content": {
                    "article_type": "how_to",
                    "length": "long",
                    "language": "de",
                    "audience": "chefs",
                },
                "formatting": {"tables": False},
                "linking": {
                    "required_links": [{"url": "https://partner.example/", "anchor": "partner"}],
                    "external_links": False,
                },
            }
        )
        prompt = article_writer.build_prompt(
            self.draft(s.model_dump()), s, "Bandra House", "facts", ["https://bandra.example/rooms"]
        )
        for expected in (
            "numbered steps",
            "about 2200 words",
            "in German",
            "Audience: chefs",
            "Do not add tables",
            "https://bandra.example/rooms",
            "https://partner.example/",
            "Do not link to any other website",
        ):
            self.assertIn(expected, prompt)

    def test_translations_start_after_the_original(self):
        settings = parse_settings({"translate": {"languages": ["es", "fr"]}}).model_dump()
        with mock.patch(START) as start:
            created = article_jobs.start_translations(self.draft(settings))
        self.assertEqual([d.language for d in created], ["es", "fr"])
        self.assertEqual(start.call_count, 2)
        self.assertEqual(created[0].settings["translate"]["languages"], [])

    def test_translation_keeps_only_the_originals_links(self):
        source = self.draft({"content": {"tone": "friendly"}})
        ContentDraft.objects.filter(pk=source.pk).update(
            status=ContentDraft.Status.READY,
            check_passed=True,
            title="T",
            keyword="k",
            markdown="## TL;DR\n\nSee [rooms](https://bandra.example/rooms).\n",
        )
        target = ContentDraft.objects.create(
            organization=self.org,
            topic="Private dining",
            settings={"content": {"language": "es"}},
            language="es",
            translation_of=source,
        )
        translated = article_writer.Translation(
            title="Cenas privadas",
            meta_description="m",
            keyword="cenas privadas",
            markdown="Ver [salas](https://bandra.example/rooms) y [otro](https://new.example/).",
        )
        with mock.patch.object(article_writer, "ask_structured", return_value=translated):
            content_drafts.generate_draft(target.id)
        target.refresh_from_db()
        self.assertEqual(target.status, ContentDraft.Status.READY)
        self.assertIn("[salas](https://bandra.example/rooms)", target.markdown)
        self.assertNotIn("new.example", target.markdown)

    def test_video_needs_a_key(self):
        with self.settings(YOUTUBE_API_KEY=""):
            self.assertIsNone(article_writer.find_video("private dining", "en"))
