"""Publishing Content articles: access, request checks, sending, updating and uncertain sends.

Run: python manage.py test apps.analyzer.tests.test_article_publishing --settings=config.settings.test
"""

from datetime import timedelta
from unittest import mock

import requests
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, ArticlePublication, ContentDraft
from apps.analyzer.services import article_publishing, article_senders
from apps.analyzer.services.article_github import OpenedPage
from apps.analyzer.services.article_html import markdown_to_html
from apps.github_agent.models import GithubInstallation
from apps.integrations.models import Integration
from apps.integrations.services import publish_errors
from apps.integrations.services.publish_errors import PublishFailed, PublishUncertain
from apps.integrations.services.shopify_articles import SavedArticle
from apps.integrations.services.wordpress_posts import SavedPost
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"
START = "apps.analyzer.services.article_publishing.start"
Pub = ArticlePublication


class HtmlTests(TestCase):
    def test_blocks(self):
        out = markdown_to_html(
            "## Why it matters\n\nRead [this](https://a.example/x) and **that**.\n\n- one\n- two\n\n"
            "1. first\n2. second\n\n| A | B |\n|---|---|\n| 1 | 2 |\n\n> Tip: book early."
        )
        self.assertIn('<h2 id="why-it-matters">Why it matters</h2>', out)
        self.assertIn('<a href="https://a.example/x" target="_blank" rel="noopener">this</a>', out)
        self.assertIn("<strong>that</strong>", out)
        self.assertIn("<ul><li>one</li><li>two</li></ul>", out)
        self.assertIn("<ol><li>first</li><li>second</li></ol>", out)
        self.assertIn("<thead><tr><th>A</th><th>B</th></tr></thead>", out)
        self.assertIn("<blockquote><p>Tip: book early.</p></blockquote>", out)

    def test_raw_html_and_bad_links_are_neutralised(self):
        out = markdown_to_html('<script>x</script> [go](javascript:alert(1)) [top](#why) "q"')
        self.assertNotIn("<script", out)
        self.assertIn("&lt;script&gt;", out)
        self.assertNotIn("javascript:", out)
        self.assertIn('<a href="#why">top</a>', out)


class Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete"
        )
        self.draft = ContentDraft.objects.create(
            organization=self.org,
            analysis_run=self.run,
            topic="Private dining",
            settings={"content": {}},
            status=ContentDraft.Status.READY,
            check_passed=True,
            title="Private dining in Bandra",
            meta_description="How to plan it.",
            markdown="## TL;DR\n\nBook early.\n",
        )
        self.wp = Integration.objects.create(
            organization=self.org,
            provider="wordpress",
            is_active=True,
            metadata={"site_url": "https://bandra.example", "username": "u"},
        )
        self.client = APIClient()
        self.base = f"/api/analyzer/runs/s/{self.run.slug}/content/"

    def send(self, email=OWNER, **body):
        with mock.patch(START) as start:
            res = self.client.post(
                f"{self.base}drafts/{self.draft.id}/publications/", {"email": email, **body}, format="json"
            )
        return res, start


class RequestTests(Base):
    def test_draft_is_the_default_and_is_started(self):
        res, start = self.send(platform="wordpress")
        self.assertEqual(res.status_code, 202)
        pub = Pub.objects.get()
        self.assertEqual((pub.mode, pub.status, pub.slug), ("draft", "queued", "private-dining-in-bandra"))
        self.assertEqual(pub.content_hash, article_publishing.content_hash(self.draft))
        start.assert_called_once_with(pub.id)

    def test_a_send_in_progress_is_reused(self):
        first, _ = self.send(platform="wordpress")
        second, start = self.send(platform="wordpress")
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["id"], first.json()["id"])
        start.assert_not_called()

    def test_unconnected_platform_is_refused(self):
        res, start = self.send(platform="shopify")
        self.assertEqual(res.status_code, 400)
        self.assertIn("Connect Shopify", res.json()["detail"])
        start.assert_not_called()

    def test_live_needs_a_passed_check_but_a_draft_does_not(self):
        ContentDraft.objects.filter(pk=self.draft.pk).update(check_passed=False)
        live, _ = self.send(platform="wordpress", mode="live")
        self.assertEqual(live.status_code, 409)
        draft, _ = self.send(platform="wordpress", mode="draft")
        self.assertEqual(draft.status_code, 202)

    def test_schedule_rules(self):
        soon = (timezone.now() + timedelta(minutes=2)).isoformat()
        res, _ = self.send(platform="wordpress", mode="scheduled", publish_at=soon)
        self.assertEqual(res.status_code, 400)
        res, _ = self.send(platform="wordpress", mode="scheduled", publish_at="not a date")
        self.assertEqual(res.status_code, 400)
        GithubInstallation.objects.create(
            organization=self.org, installation_id=7, repo_full_name="o/r", is_active=True
        )
        later = (timezone.now() + timedelta(days=2)).isoformat()
        res, _ = self.send(platform="github", mode="scheduled", publish_at=later)
        self.assertIn("can't schedule", res.json()["detail"])
        res, _ = self.send(platform="wordpress", mode="scheduled", publish_at=later)
        self.assertEqual(res.status_code, 202)

    def test_unfinished_article_is_refused(self):
        ContentDraft.objects.filter(pk=self.draft.pk).update(status=ContentDraft.Status.GENERATING)
        res, _ = self.send(platform="wordpress")
        self.assertEqual(res.status_code, 409)


class AccessTests(Base):
    def test_another_account_sees_and_sends_nothing(self):
        pub = Pub.objects.create(
            organization=self.org,
            draft=self.draft,
            platform="wordpress",
            status="done",
            mode="live",
            content_hash="x",
            slug="s",
            url="https://bandra.example/p",
        )
        self.assertEqual(
            self.client.get(f"{self.base}publish/targets/", {"email": STRANGER}).status_code, 404
        )
        self.assertEqual(self.client.get(f"{self.base}publications/", {"email": STRANGER}).status_code, 404)
        res, start = self.send(email=STRANGER, platform="wordpress")
        self.assertEqual(res.status_code, 404)
        start.assert_not_called()
        check = self.client.post(
            f"{self.base}publications/{pub.id}/check/", {"email": STRANGER}, format="json"
        )
        self.assertEqual(check.status_code, 404)

    def test_owner_lists_targets_and_publications(self):
        targets = self.client.get(f"{self.base}publish/targets/", {"email": OWNER}).json()["targets"]
        self.assertEqual(
            {t["platform"]: t["connected"] for t in targets},
            {
                "wordpress": True,
                "shopify": False,
                "github": False,
                "webflow": False,
                "wix": False,
                "hubspot": False,
                "ghost": False,
                "webhook": False,
            },
        )
        self.send(platform="wordpress")
        listed = self.client.get(f"{self.base}publications/", {"email": OWNER}).json()["publications"]
        self.assertEqual(listed[0]["title"], "Private dining in Bandra")
        detail = self.client.get(f"{self.base}drafts/{self.draft.id}/", {"email": OWNER}).json()
        self.assertEqual(len(detail["publications"]), 1)


class SendTests(Base):
    def make(self, mode="draft", platform="wordpress") -> ArticlePublication:
        return Pub.objects.create(
            organization=self.org,
            draft=self.draft,
            platform=platform,
            mode=mode,
            content_hash=article_publishing.content_hash(self.draft),
            slug="private-dining-in-bandra",
        )

    def test_wordpress_draft_is_sent_once(self):
        pub = self.make()
        saved = SavedPost(
            "41", "https://bandra.example/?p=41", "https://bandra.example/wp-admin/post.php?post=41", "draft"
        )
        with mock.patch.object(article_senders.wordpress_posts, "save_post", return_value=saved) as save:
            article_publishing.send(pub.id)
            article_publishing.send(pub.id)  # already claimed: nothing happens
        save.assert_called_once()
        self.assertEqual(save.call_args.args[1].mode, "draft")
        self.assertIn("<h2", save.call_args.args[1].html)
        pub.refresh_from_db()
        self.assertEqual((pub.status, pub.external_id), ("done", "41"))
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.status, ContentDraft.Status.READY)  # a draft doesn't mark it live

    def test_live_marks_the_article_published_and_a_resend_updates_the_post(self):
        first = self.make(mode="draft")
        Pub.objects.filter(pk=first.pk).update(status="done", external_id="41")
        pub = self.make(mode="live")
        saved = SavedPost("41", "https://bandra.example/private-dining", "", "publish")
        with mock.patch.object(article_senders.wordpress_posts, "save_post", return_value=saved) as save:
            article_publishing.send(pub.id)
        self.assertEqual(save.call_args.args[2], "41")
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.status, ContentDraft.Status.PUBLISHED)
        self.assertEqual(self.draft.published_url, "https://bandra.example/private-dining")

    def test_changed_text_stops_the_send(self):
        pub = self.make()
        ContentDraft.objects.filter(pk=self.draft.pk).update(markdown="Different text")
        with mock.patch.object(article_senders.wordpress_posts, "save_post") as save:
            article_publishing.send(pub.id)
        save.assert_not_called()
        pub.refresh_from_db()
        self.assertEqual(pub.status, "failed")
        self.assertIn("changed", pub.error)

    def test_uncertain_send_is_settled_by_looking_for_the_post(self):
        found = SavedPost("52", "https://bandra.example/?p=52", "", "draft")
        for lookup, expected in ((found, "done"), (None, "unknown")):
            pub = self.make()
            with (
                mock.patch.object(
                    article_senders.wordpress_posts, "save_post", side_effect=PublishUncertain("x")
                ),
                mock.patch.object(article_senders.wordpress_posts, "find_post", return_value=lookup),
            ):
                article_publishing.send(pub.id)
            pub.refresh_from_db()
            self.assertEqual(pub.status, expected)
            Pub.objects.filter(pk=pub.pk).update(status="failed")

    def test_refusal_is_stored(self):
        pub = self.make()
        with mock.patch.object(
            article_senders.wordpress_posts, "save_post", side_effect=PublishFailed("No.")
        ):
            article_publishing.send(pub.id)
        pub.refresh_from_db()
        self.assertEqual((pub.status, pub.error), ("failed", "No."))

    def test_shopify_updates_the_earlier_article(self):
        Integration.objects.create(
            organization=self.org,
            provider="shopify",
            is_active=True,
            metadata={"shop_domain": "s.myshopify.com", "scope": "write_content"},
        )
        first = self.make(platform="shopify")
        Pub.objects.filter(pk=first.pk).update(status="done", external_id="9", container_id="3")
        pub = self.make(platform="shopify", mode="live")
        saved = SavedArticle(
            "9", "3", "https://s.myshopify.com/blogs/news/x", "https://s.myshopify.com/admin/articles/9"
        )
        with mock.patch.object(article_senders.shopify_articles, "save_article", return_value=saved) as save:
            article_publishing.send(pub.id)
        self.assertEqual(save.call_args.args[2].article_id, "9")
        pub.refresh_from_db()
        self.assertEqual(pub.status, "done")

    def test_github_draft_opens_a_pull_request_and_live_merges_it(self):
        GithubInstallation.objects.create(
            organization=self.org, installation_id=7, repo_full_name="o/r", is_active=True
        )
        draft_pub = self.make(platform="github")
        opened = OpenedPage("12", "https://github.com/o/r/pull/12", "p", False)
        with mock.patch.object(article_senders, "open_page", return_value=opened) as open_page:
            article_publishing.send(draft_pub.id)
        self.assertFalse(open_page.call_args.args[1].merge)
        live = self.make(platform="github", mode="live")
        with mock.patch.object(article_senders, "GithubClient") as client:
            article_publishing.send(live.id)
        client.return_value.merge_pull_request.assert_called_once_with(12, mock.ANY)
        live.refresh_from_db()
        self.assertEqual(live.status, "done")


class TransportTests(TestCase):
    def test_timeout_is_uncertain_and_refused_connection_is_failed(self):
        with self.assertRaises(PublishUncertain):
            publish_errors.send(mock.Mock(side_effect=requests.Timeout()), "https://x.example")
        refused = requests.ConnectionError("Max retries exceeded (Caused by NewConnectionError(...))")
        with self.assertRaises(PublishFailed):
            publish_errors.send(mock.Mock(side_effect=refused), "https://x.example")
