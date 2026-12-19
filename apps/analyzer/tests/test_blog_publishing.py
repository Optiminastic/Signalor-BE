"""Connecting and publishing to Webflow, Wix, HubSpot and Ghost (all HTTP faked).

Run: python manage.py test apps.analyzer.tests.test_blog_publishing --settings=config.settings.test
"""

from datetime import UTC, timedelta
from unittest import mock
from xml.etree import ElementTree

import jwt
import requests
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, ArticlePublication, ContentDraft
from apps.analyzer.services import article_publishing
from apps.integrations.models import Integration
from apps.integrations.services import article_webhook
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"
START = "apps.analyzer.services.article_publishing.start"
GHOST_KEY = "6489abc:" + "ab" * 32
Pub = ArticlePublication


def resp(status=200, body=None) -> requests.Response:
    r = requests.Response()
    r.status_code = status
    r._content = b"" if body is None else __import__("json").dumps(body).encode()
    return r


class FakeHttp:
    """Scripted answers by (method, URL fragment), first match wins; records every call."""

    def __init__(self, routes: list[tuple[str, str, object]]):
        self.routes, self.calls = list(routes), []

    def _call(self, method):
        def handler(url, **kwargs):
            self.calls.append((method, url, kwargs))
            for m, fragment, answer in self.routes:
                if m == method and fragment in url:
                    if isinstance(answer, list):  # a sequence: one answer per call
                        answer = answer.pop(0) if len(answer) > 1 else answer[0]
                    if isinstance(answer, Exception):
                        raise answer
                    return answer
            raise AssertionError(f"unexpected {method} {url}")

        return handler

    def __getattr__(self, name):
        if name in ("get", "post", "put", "patch", "delete"):
            return self._call(name)
        raise AttributeError(name)

    def made(self, method, fragment) -> int:
        return sum(1 for m, url, _ in self.calls if m == method and fragment in url)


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
        self.client = APIClient()
        self.base = f"/api/analyzer/runs/s/{self.run.slug}/content/"

    def connect(self, body, http: FakeHttp, module: str, email=OWNER):
        with mock.patch(f"apps.integrations.services.{module}.requests", http):
            return self.client.post(f"{self.base}publish/connect/", {"email": email, **body}, format="json")

    def account(self, provider, **meta) -> Integration:
        acc = Integration.objects.create(
            organization=self.org, provider=provider, is_active=True, metadata=meta
        )
        acc.set_access_token(GHOST_KEY if provider == "ghost" else "secret-key-1234")
        acc.save()
        return acc

    def send(self, platform, mode="draft", http=None, module="", publish_at=None) -> Pub:
        with mock.patch(START):
            res = self.client.post(
                f"{self.base}drafts/{self.draft.id}/publications/",
                {
                    "email": OWNER,
                    "platform": platform,
                    "mode": mode,
                    "publish_at": publish_at.isoformat() if publish_at else "",
                },
                format="json",
            )
        assert res.status_code in (200, 201, 202), res.content
        pub_id = res.json()["id"]
        target = f"apps.integrations.services.{module}.requests"
        with mock.patch(target, http):
            article_publishing.send(pub_id)
        return Pub.objects.get(pk=pub_id)


SITE = {
    "id": "site1",
    "displayName": "Bandra",
    "shortName": "bandra",
    "customDomains": [{"url": "bandra.example"}],
}
FIELDS = {
    "fields": [
        {"slug": "name", "type": "PlainText"},
        {"slug": "slug", "type": "PlainText"},
        {"slug": "post-body", "type": "RichText"},
        {"slug": "post-summary", "type": "PlainText"},
    ]
}


def webflow_sites(collections):
    return [
        ("get", "/sites/site1/collections", resp(200, {"collections": collections})),
        ("get", "/sites", resp(200, {"sites": [SITE]})),
        ("get", "/collections/", resp(200, FIELDS)),
    ]


class ConnectTests(Base):
    def test_one_collection_is_saved_with_its_fields(self):
        http = FakeHttp(webflow_sites([{"id": "c1", "displayName": "Blog Posts", "slug": "blog"}]))
        res = self.connect({"platform": "webflow", "key": "wf-token-9876"}, http, "webflow_cms")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(
            res.json(), {"platform": "webflow", "name": "Bandra: Blog Posts", "key_hint": "9876"}
        )
        acc = Integration.objects.get(organization=self.org, provider="webflow")
        self.assertEqual(acc.get_access_token(), "wf-token-9876")
        self.assertEqual(
            (acc.metadata["body_field"], acc.metadata["summary_field"]), ("post-body", "post-summary")
        )
        self.assertNotIn("wf-token", str(acc.metadata))

    def test_several_collections_ask_which(self):
        cols = [
            {"id": "c1", "displayName": "Team", "slug": "team"},
            {"id": "c2", "displayName": "Blog Posts", "slug": "blog"},
        ]
        res = self.connect({"platform": "webflow", "key": "k"}, FakeHttp(webflow_sites(cols)), "webflow_cms")
        self.assertEqual(res.status_code, 409)
        self.assertEqual([c["id"] for c in res.json()["choices"]], ["c2", "c1"])  # blog-like first
        res = self.connect(
            {"platform": "webflow", "key": "k", "choice": "c1"}, FakeHttp(webflow_sites(cols)), "webflow_cms"
        )
        self.assertEqual(Integration.objects.get(provider="webflow").metadata["collection_id"], "c1")

    def test_a_refused_key_says_what_it_needs(self):
        http = FakeHttp([("get", "/sites", resp(401, {"message": "bad"}))])
        res = self.connect({"platform": "webflow", "key": "nope"}, http, "webflow_cms")
        self.assertEqual(res.status_code, 400)
        self.assertIn("cms:write", res.json()["detail"])
        self.assertFalse(Integration.objects.filter(provider="webflow").exists())

    def test_another_account_cannot_connect(self):
        res = self.connect({"platform": "webflow", "key": "k"}, FakeHttp([]), "webflow_cms", email=STRANGER)
        self.assertEqual(res.status_code, 404)

    def test_wix_needs_a_site_id_and_a_blog(self):
        bad = self.connect({"platform": "wix", "key": "k", "site": "my site"}, FakeHttp([]), "wix_blog")
        self.assertEqual(bad.status_code, 400)
        url = "https://manage.wix.com/dashboard/0a1b2c3d-1111-2222-3333-444455556666/home"
        http = FakeHttp([("post", "draft-posts/query", resp(428, {"message": "BLOG_NOT_INSTALLED"}))])
        res = self.connect({"platform": "wix", "key": "k", "site": url}, http, "wix_blog")
        self.assertIn("Wix Blog app", res.json()["detail"])
        http = FakeHttp(
            [
                ("post", "draft-posts/query", resp(200, {"draftPosts": []})),
                ("get", "/members/", resp(200, {"members": [{"id": "m1"}]})),
            ]
        )
        res = self.connect({"platform": "wix", "key": "k", "site": url}, http, "wix_blog")
        self.assertEqual(res.status_code, 200)
        meta = Integration.objects.get(provider="wix").metadata
        self.assertEqual((meta["site_id"], meta["member_id"]), ("0a1b2c3d-1111-2222-3333-444455556666", "m1"))

    def test_hubspot_blog_is_picked(self):
        blogs = {"results": [{"id": "77", "name": "News", "absoluteUrl": "https://bandra.example/news"}]}
        res = self.connect(
            {"platform": "hubspot", "key": "k"},
            FakeHttp([("get", "blog-settings", resp(200, blogs))]),
            "hubspot_blog",
        )
        self.assertEqual(res.json()["name"], "News")
        self.assertEqual(Integration.objects.get(provider="hubspot").metadata["blog_id"], "77")

    def test_ghost_refuses_a_private_address(self):
        res = self.client.post(
            f"{self.base}publish/connect/",
            {"email": OWNER, "platform": "ghost", "key": GHOST_KEY, "site": "http://127.0.0.1:2368"},
            format="json",
        )
        self.assertEqual(res.status_code, 400)
        self.assertIn("public", res.json()["detail"])

    def test_ghost_connects_and_signs_its_requests(self):
        http = FakeHttp([("get", "/site/", resp(200, {"site": {"title": "Bandra Journal"}}))])
        with (
            mock.patch("apps.analyzer.services.article_senders_blogs.validate_public_url"),
            mock.patch("apps.analyzer.services.article_senders_blogs.guarded_session", return_value=http),
        ):
            res = self.client.post(
                f"{self.base}publish/connect/",
                {"email": OWNER, "platform": "ghost", "key": GHOST_KEY, "site": "journal.example/ghost/"},
                format="json",
            )
        self.assertEqual(res.json()["name"], "Bandra Journal")
        method, url, kwargs = http.calls[0]
        self.assertEqual(url, "https://journal.example/ghost/api/admin/site/")
        token = kwargs["headers"]["Authorization"].removeprefix("Ghost ")
        self.assertEqual(jwt.get_unverified_header(token)["kid"], "6489abc")
        claims = jwt.decode(token, bytes.fromhex("ab" * 32), algorithms=["HS256"], audience="/admin/")
        self.assertLessEqual(claims["exp"] - claims["iat"], 300)

    def test_disconnect_and_the_target_list(self):
        self.account("hubspot", blog_id="77", name="News")
        targets = {t["platform"]: t for t in article_publishing.targets(self.org)}
        self.assertEqual(len(targets), 8)
        self.assertTrue(targets["hubspot"]["connected"])
        self.assertFalse(targets["webflow"]["can_schedule"] or targets["wix"]["can_schedule"])
        res = self.client.delete(f"{self.base}publish/connect/hubspot/?email={OWNER}")
        self.assertEqual(res.status_code, 204)
        self.assertFalse(article_publishing.targets(self.org)[5]["connected"])
        self.assertEqual(
            self.client.delete(f"{self.base}publish/connect/hubspot/?email={OWNER}").status_code, 404
        )


WF_META = {
    "site_id": "site1",
    "collection_id": "c1",
    "label": "Bandra: Blog",
    "path": "blog",
    "domain": "bandra.example",
    "body_field": "post-body",
    "summary_field": "post-summary",
    "name": "x",
}


class WebflowSendTests(Base):
    def setUp(self):
        super().setUp()
        self.account("webflow", **WF_META)

    def test_draft_is_a_staged_item(self):
        http = FakeHttp([("post", "/collections/c1/items", resp(202, {"id": "i1"}))])
        pub = self.send("webflow", "draft", http, "webflow_cms")
        self.assertEqual((pub.status, pub.external_id, pub.url), ("done", "i1", ""))
        body = http.calls[0][2]["json"]
        self.assertTrue(body["isDraft"])
        self.assertEqual(body["fieldData"]["slug"], "private-dining-in-bandra")
        self.assertIn("<h2", body["fieldData"]["post-body"])
        self.assertEqual(http.made("post", "/items/publish"), 0)

    def test_a_failed_publish_keeps_the_item_and_the_next_send_updates_it(self):
        http = FakeHttp(
            [
                ("post", "/items/publish", resp(400, {"message": "Domain not published"})),
                ("post", "/collections/c1/items", resp(202, {"id": "i1"})),
            ]
        )
        pub = self.send("webflow", "live", http, "webflow_cms")
        self.assertEqual((pub.status, pub.external_id), ("failed", "i1"))
        http = FakeHttp(
            [
                ("post", "/items/publish", resp(202, {"publishedItemIds": ["i1"]})),
                ("patch", "/collections/c1/items/i1", resp(200, {"id": "i1"})),
            ]
        )
        pub = self.send("webflow", "live", http, "webflow_cms")
        self.assertEqual(http.made("post", "/collections/c1/items"), 1)  # only the publish, no new item
        self.assertEqual(
            (pub.status, pub.url), ("done", "https://bandra.example/blog/private-dining-in-bandra")
        )

    def test_an_unanswered_create_is_looked_up(self):
        http = FakeHttp(
            [
                ("post", "/collections/c1/items", requests.Timeout()),
                ("get", "/collections/c1/items", resp(200, {"items": [{"id": "i9"}]})),
            ]
        )
        pub = self.send("webflow", "draft", http, "webflow_cms")
        self.assertEqual((pub.status, pub.external_id), ("done", "i9"))

    def test_an_unanswered_create_that_isnt_there_is_unknown(self):
        http = FakeHttp(
            [
                ("post", "/collections/c1/items", requests.Timeout()),
                ("get", "/collections/c1/items", resp(200, {"items": []})),
            ]
        )
        pub = self.send("webflow", "draft", http, "webflow_cms")
        self.assertEqual((pub.status, pub.external_id), ("unknown", ""))

    def test_scheduling_is_refused(self):
        with mock.patch(START):
            res = self.client.post(
                f"{self.base}drafts/{self.draft.id}/publications/",
                {
                    "email": OWNER,
                    "platform": "webflow",
                    "mode": "scheduled",
                    "publish_at": (timezone.now() + timedelta(days=2)).isoformat(),
                },
                format="json",
            )
        self.assertEqual(res.status_code, 400)
        self.assertIn("can't schedule", res.json()["detail"])


class WixSendTests(Base):
    def test_live_post_is_converted_then_published(self):
        self.account("wix", site_id="0a1b2c3d-1111-2222-3333-444455556666", member_id="m1", name="Wix")
        post = {
            "draftPost": {
                "id": "p1",
                "url": {"base": "https://bandra.example", "path": "/post/private-dining"},
            }
        }
        http = FakeHttp(
            [
                ("post", "convert/to-ricos", resp(200, {"document": {"nodes": []}})),
                ("post", "/blog/v3/draft-posts", resp(200, post)),
            ]
        )
        pub = self.send("wix", "live", http, "wix_blog")
        self.assertEqual((pub.status, pub.url), ("done", "https://bandra.example/post/private-dining"))
        create = [c for c in http.calls if c[1].endswith("/blog/v3/draft-posts")][0][2]
        self.assertTrue(create["json"]["publish"])
        self.assertEqual(create["headers"]["wix-site-id"], "0a1b2c3d-1111-2222-3333-444455556666")
        self.assertNotIn("memberId", create["json"]["draftPost"])


class HubspotSendTests(Base):
    def setUp(self):
        super().setUp()
        self.account("hubspot", blog_id="77", name="News")

    def test_scheduled_post(self):
        http = FakeHttp(
            [
                ("post", "/blogs/posts/schedule", resp(204)),
                (
                    "post",
                    "/blogs/posts",
                    resp(201, {"id": "h1", "url": "https://bandra.example/news/x", "state": "DRAFT"}),
                ),
            ]
        )
        when = timezone.now() + timedelta(days=3)
        pub = self.send("hubspot", "scheduled", http, "hubspot_blog", publish_at=when)
        self.assertEqual((pub.status, pub.external_id, pub.container_id), ("done", "h1", "77"))
        self.assertEqual(http.made("post", "/blogs/posts/schedule"), 1)

    def test_a_live_post_is_changed_through_its_draft_copy(self):
        Pub.objects.create(
            organization=self.org,
            draft=self.draft,
            platform="hubspot",
            mode="live",
            status="done",
            content_hash="h",
            slug="s",
            external_id="h1",
            container_id="77",
        )
        http = FakeHttp(
            [
                ("get", "/blogs/posts/h1", resp(200, {"id": "h1", "state": "PUBLISHED"})),
                ("patch", "/blogs/posts/h1/draft", resp(200, {"id": "h1"})),
            ]
        )
        pub = self.send("hubspot", "draft", http, "hubspot_blog")
        self.assertEqual(pub.status, "done")
        self.assertEqual(http.made("patch", "/blogs/posts/h1/draft"), 1)
        http = FakeHttp([("get", "/blogs/posts/h1", resp(200, {"id": "h1", "state": "PUBLISHED"}))])
        pub = self.send(
            "hubspot", "scheduled", http, "hubspot_blog", publish_at=timezone.now() + timedelta(days=2)
        )
        self.assertEqual(pub.status, "failed")
        self.assertIn("already live", pub.error)


class GhostSendTests(Base):
    def setUp(self):
        super().setUp()
        self.account("ghost", admin_url="https://journal.example", name="Journal")

    def ghost_send(self, mode, http, when=None) -> Pub:
        with (
            mock.patch("apps.analyzer.services.article_senders_blogs.validate_public_url"),
            mock.patch("apps.analyzer.services.article_senders_blogs.guarded_session", return_value=http),
        ):
            return self.send("ghost", mode, FakeHttp([]), "ghost_admin", publish_at=when)

    def test_draft_then_live_post_cant_go_back_to_draft(self):
        made = {"posts": [{"id": "g1", "url": "https://journal.example/x/", "status": "draft"}]}
        http = FakeHttp([("post", "/posts/?source=html", resp(201, made))])
        pub = self.ghost_send("draft", http)
        self.assertEqual(
            (pub.status, pub.url, pub.edit_url),
            ("done", "", "https://journal.example/ghost/#/editor/post/g1"),
        )
        self.assertEqual(http.calls[0][2]["json"]["posts"][0]["status"], "draft")
        live = {"posts": [{"id": "g1", "status": "published", "updated_at": "2026-12-17T10:00:00.000Z"}]}
        http = FakeHttp([("get", "/posts/g1/", resp(200, live))])
        pub = self.ghost_send("draft", http)
        self.assertEqual(pub.status, "failed")
        self.assertIn("already live on Ghost", pub.error)

    def test_scheduled_sends_the_time(self):
        when = timezone.now() + timedelta(days=2)
        http = FakeHttp([("post", "/posts/?source=html", resp(201, {"posts": [{"id": "g2", "url": "u"}]}))])
        pub = self.ghost_send("scheduled", http, when)
        sent = http.calls[0][2]["json"]["posts"][0]
        self.assertEqual(sent["status"], "scheduled")
        self.assertTrue(sent["published_at"].startswith(when.astimezone(UTC).strftime("%Y-%m-%dT%H:%M")))
        self.assertEqual(pub.status, "done")


class WebhookTests(Base):
    def connect_hook(self, http, url="https://hooks.bandra.example/signalor"):
        with (
            mock.patch("apps.analyzer.services.article_senders_blogs.validate_public_url"),
            mock.patch("apps.analyzer.services.article_senders_blogs.guarded_session", return_value=http),
        ):
            return self.client.post(
                f"{self.base}publish/connect/",
                {"email": OWNER, "platform": "webhook", "site": url},
                format="json",
            )

    def test_connect_pings_and_shows_the_secret_once(self):
        http = FakeHttp([("post", "hooks.bandra.example", resp(200, {}))])
        res = self.connect_hook(http)
        self.assertEqual(res.status_code, 200)
        secret = res.json()["secret"]
        acc = Integration.objects.get(provider="webhook")
        self.assertEqual(acc.get_access_token(), secret)
        self.assertNotIn(secret, str(acc.metadata))
        _, _, kwargs = http.calls[0]
        self.assertFalse(kwargs["allow_redirects"])
        stamp = kwargs["headers"]["X-Signalor-Signature"].split(",")[0].removeprefix("t=")
        expected = article_webhook.signature(secret, int(stamp), kwargs["data"])
        self.assertEqual(kwargs["headers"]["X-Signalor-Signature"], expected)
        targets = self.client.get(f"{self.base}publish/targets/", {"email": OWNER}).json()["targets"]
        self.assertNotIn(secret, str(targets))

    def test_a_failing_or_plain_http_address_is_refused(self):
        res = self.connect_hook(FakeHttp([("post", "hooks", resp(500, {"error": "boom"}))]))
        self.assertEqual(res.status_code, 400)
        self.assertIn("2xx", res.json()["detail"])
        res = self.connect_hook(FakeHttp([]), url="http://hooks.bandra.example/x")
        self.assertIn("https", res.json()["detail"])
        self.assertFalse(Integration.objects.filter(provider="webhook").exists())

    def test_send_carries_the_article_and_records_the_answer(self):
        self.account("webhook", url="https://hooks.bandra.example/signalor", name="hooks")
        answer = {
            "id": "cms-42",
            "url": "https://bandra.example/journal/private-dining",
            "edit_url": "javascript:x",
        }
        http = FakeHttp([("post", "hooks.bandra.example", resp(200, answer))])
        with (
            mock.patch("apps.analyzer.services.article_senders_blogs.validate_public_url"),
            mock.patch("apps.analyzer.services.article_senders_blogs.guarded_session", return_value=http),
        ):
            pub = self.send("webhook", "live", FakeHttp([]), "article_webhook")
        self.assertEqual(
            (pub.status, pub.external_id, pub.url, pub.edit_url),
            ("done", "cms-42", "https://bandra.example/journal/private-dining", ""),
        )
        sent = __import__("json").loads(http.calls[0][2]["data"])
        self.assertEqual(
            (sent["event"], sent["article_id"], sent["mode"]), ("article.publish", self.draft.id, "live")
        )
        self.assertIn("<h2", sent["html"])


class ExportTests(Base):
    def test_file_has_finished_articles_as_drafts(self):
        writing = ContentDraft.objects.create(
            organization=self.org, topic="x", settings={}, status="generating"
        )
        self.draft.markdown = "## Menu\n\nUse ]]> carefully & well.\n"
        self.draft.save()
        res = self.client.get(
            f"{self.base}export/", {"email": OWNER, "ids": f"{self.draft.id},{writing.id},abc"}
        )
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual((data["count"], data["filename"]), (1, "bandra-house-articles.xml"))
        root = ElementTree.fromstring(data["content"])
        ns = {"wp": "http://wordpress.org/export/1.2/", "content": "http://purl.org/rss/1.0/modules/content/"}
        items = root.findall("./channel/item")
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0].findtext("wp:status", namespaces=ns), "draft")
        self.assertEqual(items[0].findtext("wp:post_name", namespaces=ns), "private-dining-in-bandra")
        self.assertIn("Use ]]&gt; carefully", items[0].findtext("content:encoded", namespaces=ns))

    def test_nothing_finished_and_other_brands(self):
        res = self.client.get(f"{self.base}export/", {"email": OWNER, "ids": "999999"})
        self.assertEqual(res.status_code, 400)
        res = self.client.get(f"{self.base}export/", {"email": STRANGER, "ids": str(self.draft.id)})
        self.assertEqual(res.status_code, 404)
