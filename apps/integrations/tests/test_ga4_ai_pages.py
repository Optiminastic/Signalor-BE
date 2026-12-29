"""Pages AI assistants send visitors to, read from the brand's own GA4 property."""

from unittest.mock import patch

from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from apps.integrations.models import Integration
from apps.integrations.services.ai_sources import aggregate_ai_pages, ai_engine_for_source, clean_path
from apps.organizations.models import Organization

OWNER = "owner@brand.in"


class AiEngineForSourceTests(SimpleTestCase):
    def test_names_the_assistant_a_source_belongs_to(self):
        cases = {
            "chatgpt.com": "ChatGPT",
            "chat.openai.com": "ChatGPT",
            "www.perplexity.ai": "Perplexity",
            "gemini.google.com": "Gemini",
            "claude.ai": "Claude",
            "copilot.microsoft.com": "Copilot",
            "ChatGPT": "ChatGPT",
            "https://perplexity.ai/search": "Perplexity",
        }
        for source, engine in cases.items():
            self.assertEqual(ai_engine_for_source(source), engine, source)

    def test_other_sources_are_not_assistants(self):
        for source in ("google", "(direct)", "facebook.com", "", "notperplexity.ai.evil.com"):
            self.assertIsNone(ai_engine_for_source(source), source)

    def test_google_search_is_not_gemini(self):
        self.assertIsNone(ai_engine_for_source("google.com"))


class AggregateAiPagesTests(SimpleTestCase):
    def test_sums_sessions_per_page_and_assistant_busiest_first(self):
        rows = [
            ("chatgpt.com", "/pricing?x=1", 5),
            ("chatgpt.com", "/pricing", 3),
            ("perplexity.ai", "/pricing", 4),
            ("claude.ai", "/blog/a", 2),
            ("google", "/pricing", 900),
        ]
        pages = aggregate_ai_pages(rows)
        self.assertEqual([p["path"] for p in pages], ["/pricing", "/blog/a"])
        self.assertEqual(pages[0]["sessions"], 12)
        self.assertEqual(
            pages[0]["engines"],
            [{"engine": "ChatGPT", "sessions": 8}, {"engine": "Perplexity", "sessions": 4}],
        )

    def test_ignores_unset_pages_and_empty_sessions(self):
        rows = [("chatgpt.com", "(not set)", 4), ("chatgpt.com", "/a", 0)]
        self.assertEqual(aggregate_ai_pages(rows), [])

    def test_keeps_only_the_busiest_pages(self):
        rows = [("chatgpt.com", f"/p{n}", n + 1) for n in range(5)]
        self.assertEqual([p["path"] for p in aggregate_ai_pages(rows, limit=2)], ["/p4", "/p3"])

    def test_clean_path_drops_the_query(self):
        self.assertEqual(clean_path("/a/b?utm=1"), "/a/b")
        self.assertEqual(clean_path("/"), "/")


class GaAiPagesViewTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.url = reverse("integrations:ga-ai-pages")

    def _connect(self):
        Integration.objects.create(
            organization=self.org,
            provider=Integration.Provider.GOOGLE_ANALYTICS,
            is_active=True,
            metadata={"property_id": "1"},
        )

    def test_not_connected_is_404(self):
        resp = self.client.get(self.url, {"email": OWNER, "org_id": self.org.id})
        self.assertEqual(resp.status_code, 404)

    def test_someone_elses_brand_is_refused(self):
        other = Organization.objects.create(name="Other", url="https://o.in", owner_email="x@o.in")
        resp = self.client.get(self.url, {"email": OWNER, "org_id": other.id})
        self.assertEqual(resp.status_code, 403)

    def test_returns_the_pages_from_ga4(self):
        self._connect()
        payload = {
            "date_start": "2026-12-01",
            "date_end": "2026-12-30",
            "pages": [{"path": "/a", "sessions": 3, "engines": []}],
        }
        with patch("apps.integrations.services.ga4.fetch_ga4_ai_pages", return_value=payload) as fetch:
            resp = self.client.get(self.url, {"email": OWNER, "org_id": self.org.id, "days": 7})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json()["pages"][0]["path"], "/a")
        self.assertEqual(fetch.call_args.kwargs["days"], 7)

    def test_a_ga4_failure_is_a_502_not_a_crash(self):
        self._connect()
        with patch("apps.integrations.services.ga4.fetch_ga4_ai_pages", side_effect=RuntimeError("quota")):
            resp = self.client.get(self.url, {"email": OWNER, "org_id": self.org.id})
        self.assertEqual(resp.status_code, 502)
