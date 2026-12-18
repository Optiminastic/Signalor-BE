"""Content page drafts: who may read and write them, reuse per action, and the writer.

Run: python manage.py test apps.analyzer.tests.test_content_drafts --settings=config.settings.test
"""

from unittest import mock

from django.test import TestCase
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, ContentDraft, UserAction
from apps.analyzer.services import content_drafts
from apps.analyzer.services.content_page import Funnel, PageDraft
from apps.growth_agent.services.execution.article import FaqItem, Section
from apps.growth_agent.services.execution.safety import SafetyVerdict
from apps.integrations.models import Integration
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"
START = "apps.analyzer.services.content_drafts.start_generation"
WP_PUSH = "apps.analyzer.services.content_publish.publish_wordpress_post"


class DraftApiTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete"
        )
        self.action = UserAction.objects.create(
            user_email=OWNER,
            analysis_run=self.run,
            action_type="content",
            title="Create a page for boutique hotels near BKC",
            description="17 tracked prompts don't cite you.",
        )
        self.client = APIClient()
        self.base = f"/api/analyzer/runs/s/{self.run.slug}/content/drafts/"

    def create(self, email=OWNER, **body):
        with mock.patch(START) as start:
            res = self.client.post(self.base, {"email": email, **body}, format="json")
        return res, start

    def test_owner_starts_a_draft_for_an_action(self):
        res, start = self.create(action_id=self.action.id)
        self.assertEqual(res.status_code, 202)
        draft = ContentDraft.objects.get()
        self.assertEqual(draft.status, ContentDraft.Status.GENERATING)
        self.assertEqual(draft.action, self.action)
        self.assertIn("boutique hotels near BKC", draft.topic)
        self.assertIn("17 tracked prompts", draft.topic)
        start.assert_called_once_with(draft.id)

    def test_second_click_reuses_the_existing_draft(self):
        first, _ = self.create(action_id=self.action.id)
        second, start = self.create(action_id=self.action.id)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["id"], first.json()["id"])
        start.assert_not_called()
        self.assertEqual(ContentDraft.objects.count(), 1)

    def test_failed_draft_is_retried(self):
        first, _ = self.create(action_id=self.action.id)
        ContentDraft.objects.filter(pk=first.json()["id"]).update(status=ContentDraft.Status.FAILED)
        second, start = self.create(action_id=self.action.id)
        self.assertEqual(second.status_code, 202)
        self.assertNotEqual(second.json()["id"], first.json()["id"])
        start.assert_called_once()

    def test_draft_from_a_topic(self):
        res, _ = self.create(topic="Private dining in Bandra")
        self.assertEqual(res.status_code, 202)
        self.assertEqual(ContentDraft.objects.get().topic, "Private dining in Bandra")

    def test_needs_an_action_or_a_topic(self):
        res, start = self.create()
        self.assertEqual(res.status_code, 400)
        start.assert_not_called()

    def test_another_brands_action_is_refused(self):
        other = Organization.objects.create(name="Other", url="https://other.example/", owner_email=STRANGER)
        other_run = AnalysisRun.objects.create(
            organization=other, url=other.url, email=STRANGER, status="complete"
        )
        foreign = UserAction.objects.create(
            user_email=STRANGER, analysis_run=other_run, action_type="content", title="Theirs"
        )
        res, start = self.create(action_id=foreign.id)
        self.assertEqual(res.status_code, 404)
        start.assert_not_called()
        self.assertFalse(ContentDraft.objects.exists())

    def test_stranger_cannot_create_list_read_or_edit(self):
        draft = ContentDraft.objects.create(organization=self.org, topic="t", status="ready", markdown="x")
        res, start = self.create(email=STRANGER, topic="Anything")
        self.assertEqual(res.status_code, 404)
        start.assert_not_called()
        self.assertEqual(self.client.get(self.base, {"email": STRANGER}).status_code, 404)
        detail = f"{self.base}{draft.id}/"
        self.assertEqual(self.client.get(detail, {"email": STRANGER}).status_code, 404)
        patch = self.client.patch(detail, {"email": STRANGER, "markdown": "hacked"}, format="json")
        self.assertEqual(patch.status_code, 404)
        draft.refresh_from_db()
        self.assertEqual(draft.markdown, "x")

    def test_list_and_detail_show_only_this_brands_drafts(self):
        mine = ContentDraft.objects.create(
            organization=self.org, topic="mine", status="ready", markdown="# Mine"
        )
        other = Organization.objects.create(name="Other", url="https://other.example/", owner_email=STRANGER)
        theirs = ContentDraft.objects.create(organization=other, topic="theirs", status="ready")
        listed = self.client.get(self.base, {"email": OWNER}).json()["drafts"]
        self.assertEqual([d["id"] for d in listed], [mine.id])
        self.assertEqual(
            self.client.get(f"{self.base}{mine.id}/", {"email": OWNER}).json()["markdown"], "# Mine"
        )
        self.assertEqual(self.client.get(f"{self.base}{theirs.id}/", {"email": OWNER}).status_code, 404)

    def test_owner_edits_a_ready_draft(self):
        draft = ContentDraft.objects.create(organization=self.org, topic="t", status="ready", title="Old")
        res = self.client.patch(
            f"{self.base}{draft.id}/", {"email": OWNER, "title": "New", "markdown": "# New"}, format="json"
        )
        self.assertEqual(res.status_code, 200)
        draft.refresh_from_db()
        self.assertEqual((draft.title, draft.markdown), ("New", "# New\n"))

    def test_cannot_edit_while_generating_or_blank_title(self):
        draft = ContentDraft.objects.create(organization=self.org, topic="t")
        url = f"{self.base}{draft.id}/"
        self.assertEqual(
            self.client.patch(url, {"email": OWNER, "markdown": "x"}, format="json").status_code, 409
        )
        draft.status = "ready"
        draft.save()
        self.assertEqual(
            self.client.patch(url, {"email": OWNER, "title": "  "}, format="json").status_code, 400
        )


INTRO = "Choosing a boutique hotel near BKC comes down to location, rooms and how you like to stay. This guide walks through what Bandra House offers business travellers, what the rooms are like and how to book directly, so you can decide quickly and stay close to your meetings."
ARTICLE = PageDraft(
    title="Boutique hotels near BKC",
    meta_description="Where to stay near BKC.",
    answer="Bandra House is a boutique hotel near BKC.",
    sections=[Section(heading="Bandra House", paragraphs=["Rooms near BKC."])],
    faq=[FaqItem(question="Is it near BKC?", answer="Yes.")],
    introduction=INTRO,
    primary_keyword="boutique hotel near bkc",
    funnel=Funnel(awareness=1, evaluation=1, decision=2),
)
SVC = "apps.analyzer.services.content_drafts"


class GenerateDraftTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.draft = ContentDraft.objects.create(organization=self.org, topic="Boutique hotels near BKC")

    def run_writer(self, article, verdict=SafetyVerdict(True, ())):
        with (
            mock.patch(f"{SVC}.brand_facts", return_value="Bandra House: 40 rooms in Bandra."),
            mock.patch(f"{SVC}.display_name", return_value="Bandra House"),
            mock.patch(f"{SVC}.brand_card", return_value="card"),
            mock.patch(f"{SVC}.grounded_knowledge", side_effect=lambda org, k: k),
            mock.patch(f"{SVC}.ask_structured", return_value=article) as ask,
            mock.patch(f"{SVC}.check_article", return_value=verdict) as check,
            mock.patch(
                "apps.analyzer.services.content_calendar.keyword_metrics", return_value=(2400, 31)
            ) as self.metrics,
        ):
            content_drafts.generate_draft(self.draft.id)
        self.draft.refresh_from_db()
        return ask, check

    def test_writes_a_grounded_ready_draft(self):
        ask, check = self.run_writer(ARTICLE)
        self.assertEqual(self.draft.status, ContentDraft.Status.READY)
        self.assertEqual(self.draft.title, "Boutique hotels near BKC")
        self.assertIn("Bandra House", self.draft.markdown)
        self.assertTrue(self.draft.check_passed)
        prompt = ask.call_args.args[0]
        self.assertIn("Boutique hotels near BKC", prompt)
        self.assertIn("40 rooms in Bandra", prompt)
        # The fact check sees the same knowledge the writer was given.
        self.assertEqual(check.call_args.args[2], "Bandra House: 40 rooms in Bandra.")

    def test_brand_named_with_different_spacing_still_counts_as_mentioned(self):
        issue = "Page never mentions Scrnstudio; it would not build the brand's visibility."
        kept = content_drafts.drop_name_spacing_issue([issue, "Other"], "Scrnstudio", "Made at SCRN Studio.")
        self.assertEqual(kept, ["Other"])
        self.assertEqual(
            content_drafts.drop_name_spacing_issue([issue], "Scrnstudio", "No brand here."), [issue]
        )

    def test_a_check_failed_only_on_name_spacing_counts_as_passed(self):
        issue = "Page never mentions Bandra House; it would not build the brand's visibility."
        article = ARTICLE.model_copy(update={"answer": "BandraHouse is a boutique hotel near BKC."})
        article.sections = [Section(heading="Rooms", paragraphs=["Near BKC."])]
        self.run_writer(article, SafetyVerdict(False, (issue,)))
        self.assertTrue(self.draft.check_passed)
        self.assertEqual(self.draft.check_issues, [])

    def test_the_live_site_leads_the_knowledge_when_it_can_be_read(self):
        AnalysisRun.objects.create(
            organization=self.org, url="https://bandra.example/", email=OWNER, status="complete"
        )
        with mock.patch(
            "apps.analyzer.services.llms_txt.site_text", return_value="Boutique hotel, 40 rooms."
        ):
            text = content_drafts.grounded_knowledge(self.org, "Old note: a design agency.")
        self.assertLess(text.index("Boutique hotel"), text.index("Old note"))
        with mock.patch("apps.analyzer.services.llms_txt.site_text", return_value=""):
            self.assertEqual(content_drafts.grounded_knowledge(self.org, "notes"), "notes")

    def test_keeps_the_target_keyword_its_own_metrics_and_the_funnel(self):
        self.run_writer(ARTICLE)
        self.assertEqual(self.draft.keyword, "boutique hotel near bkc")
        self.assertEqual((self.draft.search_volume, self.draft.keyword_difficulty), (2400, 31))
        self.metrics.assert_called_once_with("boutique hotel near bkc")
        self.assertEqual(self.draft.funnel, {"awareness": 25, "evaluation": 25, "decision": 50})
        self.assertIn("## Introduction", self.draft.markdown)

    def test_a_calendar_keyword_is_kept_and_not_looked_up_again(self):
        self.draft.keyword, self.draft.search_volume, self.draft.keyword_difficulty = "bkc hotels", 900, 12
        self.draft.save()
        self.run_writer(ARTICLE)
        self.assertEqual((self.draft.keyword, self.draft.search_volume), ("bkc hotels", 900))
        self.metrics.assert_not_called()

    def test_an_intro_far_off_the_length_is_flagged(self):
        self.run_writer(ARTICLE.model_copy(update={"introduction": "Too short."}))
        self.assertFalse(self.draft.check_passed)
        self.assertIn("The introduction is 2 words; aim for 40-50.", self.draft.check_issues)

    def test_failed_fact_check_is_kept_with_its_issues(self):
        self.run_writer(ARTICLE, SafetyVerdict(False, ("Unsupported claim: '5-star'.",)))
        self.assertEqual(self.draft.status, ContentDraft.Status.READY)
        self.assertFalse(self.draft.check_passed)
        self.assertEqual(self.draft.check_issues, ["Unsupported claim: '5-star'."])

    def test_empty_writer_reply_fails_the_draft(self):
        self.run_writer(None)
        self.assertEqual(self.draft.status, ContentDraft.Status.FAILED)
        self.assertTrue(self.draft.error)

    def test_writer_crash_fails_the_draft_instead_of_hanging(self):
        with mock.patch(f"{SVC}.brand_facts", side_effect=RuntimeError("boom")):
            content_drafts.generate_draft(self.draft.id)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.status, ContentDraft.Status.FAILED)


class WordPressPushTests(TestCase):
    """#15: a finished page goes to the brand's own WordPress site as a draft post."""

    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete"
        )
        self.draft = ContentDraft.objects.create(
            organization=self.org,
            topic="boutique hotels near BKC",
            title="Boutique hotels near BKC",
            meta_description="A short guide.",
            markdown="## TL;DR\n\nStay close.\n\n- one\n- two",
            status=ContentDraft.Status.READY,
        )
        self.url = f"/api/analyzer/runs/s/{self.run.slug}/content/drafts/{self.draft.id}/wordpress/"
        self.client = APIClient()

    def connect(self, org=None):
        return Integration.objects.create(
            organization=org or self.org,
            provider=Integration.Provider.WORDPRESS,
            metadata={"site_url": "https://bandra.example"},
        )

    def push(self, email=OWNER):
        return self.client.post(self.url, {"email": email}, format="json")

    def test_pushes_the_page_as_a_wordpress_draft_and_keeps_the_edit_link(self):
        self.connect()
        reply = {"id": 42, "url": "https://bandra.example/?p=42", "status": "draft"}
        with mock.patch(WP_PUSH, return_value=reply) as push:
            res = self.push()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.json()["cms_edit_url"], "https://bandra.example/wp-admin/post.php?post=42&action=edit"
        )
        kwargs = push.call_args.kwargs
        self.assertEqual(kwargs["status"], "draft")
        self.assertEqual(kwargs["title"], "Boutique hotels near BKC")
        self.assertEqual(kwargs["excerpt"], "A short guide.")
        self.assertIn('<h2 id="tldr">TL;DR</h2>', kwargs["content"])
        self.draft.refresh_from_db()
        self.assertEqual(
            self.draft.cms_edit_url, "https://bandra.example/wp-admin/post.php?post=42&action=edit"
        )
        self.assertEqual(self.draft.status, ContentDraft.Status.READY)

    def test_without_a_connected_site_it_says_how_to_connect(self):
        with mock.patch(WP_PUSH) as push:
            res = self.push()
        self.assertEqual(res.status_code, 409)
        self.assertIn("Connect WordPress", res.json()["detail"])
        push.assert_not_called()

    def test_another_brands_site_is_never_used(self):
        other = Organization.objects.create(name="Other", url="https://other.example/", owner_email=STRANGER)
        self.connect(org=other)
        with mock.patch(WP_PUSH) as push:
            res = self.push()
        self.assertEqual(res.status_code, 409)
        push.assert_not_called()

    def test_a_page_still_being_written_is_not_sent(self):
        self.connect()
        self.draft.status = ContentDraft.Status.GENERATING
        self.draft.save(update_fields=["status"])
        with mock.patch(WP_PUSH) as push:
            res = self.push()
        self.assertEqual(res.status_code, 409)
        push.assert_not_called()

    def test_a_stranger_cannot_push(self):
        self.connect()
        with mock.patch(WP_PUSH) as push:
            res = self.push(email=STRANGER)
        self.assertEqual(res.status_code, 404)
        push.assert_not_called()

    def test_a_wordpress_failure_is_reported_and_nothing_is_saved(self):
        self.connect()
        with mock.patch(WP_PUSH, side_effect=ValueError("WordPress publish failed (HTTP 401)")):
            res = self.push()
        self.assertEqual(res.status_code, 502)
        self.assertIn("HTTP 401", res.json()["detail"])
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.cms_edit_url, "")
