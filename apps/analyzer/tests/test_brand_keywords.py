"""Onboarding keyword suggestions: cleaning, generation and the token-gated endpoint."""

import json
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from apps.analyzer.onboarding_security import mint_token
from apps.analyzer.pipeline.brand_keywords import clean_keywords, generate_brand_keywords
from apps.analyzer.pipeline.schemas import KeywordList

# The Django test client's REMOTE_ADDR; onboarding tokens are IP-bound.
TEST_CLIENT_IP = "127.0.0.1"
URL = "/api/analyzer/suggest-keywords/"


class CleanKeywordsTests(SimpleTestCase):
    def test_lowercases_trims_and_dedupes(self):
        raw = ["CRM for Small Business", "  crm   for small business ", "email marketing"]
        self.assertEqual(clean_keywords(raw, "Acme"), ["crm for small business", "email marketing"])

    def test_drops_keywords_that_name_the_brand(self):
        raw = ["acme crm", "best crm tools", "what is ACME"]
        self.assertEqual(clean_keywords(raw, "Acme"), ["best crm tools"])

    def test_drops_sentences_and_blanks(self):
        raw = ["", "   ", "how do i pick a crm for my small team this year please", "crm pricing"]
        self.assertEqual(clean_keywords(raw, "Acme"), ["crm pricing"])

    def test_keeps_everything_when_there_is_no_brand_name(self):
        self.assertEqual(clean_keywords(["crm"], ""), ["crm"])


class GenerateBrandKeywordsTests(SimpleTestCase):
    @patch("core.llm.structured.ask_structured")
    def test_returns_cleaned_keywords(self, ask):
        ask.return_value = KeywordList(["Acme CRM", "CRM for startups", "sales pipeline software"])
        keywords = generate_brand_keywords("Acme", "https://acme.com", count=5)
        self.assertEqual(keywords, ["crm for startups", "sales pipeline software"])

    @patch("core.llm.structured.ask_structured")
    def test_scopes_the_cache_to_the_domain(self, ask):
        ask.return_value = KeywordList(["crm for startups"])
        generate_brand_keywords("Acme", "https://www.acme.com/pricing")
        self.assertEqual(ask.call_args.kwargs["cache_scope"], "acme.com")

    @patch("core.llm.structured.ask_structured", return_value=None)
    def test_no_answer_means_no_keywords(self, _ask):
        self.assertEqual(generate_brand_keywords("Acme", "https://acme.com"), [])


class SuggestKeywordsViewTests(TestCase):
    def _post(self, payload, token=True):
        headers = {"x-onboarding-token": mint_token(TEST_CLIENT_IP)} if token else {}
        return self.client.post(URL, json.dumps(payload), content_type="application/json", headers=headers)

    def test_requires_an_onboarding_token(self):
        self.assertEqual(self._post({"brand_name": "Acme"}, token=False).status_code, 401)

    def test_requires_a_brand_name(self):
        self.assertEqual(self._post({"brand_url": "https://acme.com"}).status_code, 400)

    @patch("apps.analyzer.views.keywords.site_snapshot", return_value=("page text", "meta"))
    @patch("apps.analyzer.pipeline.brand_keywords.generate_brand_keywords")
    def test_returns_the_suggested_keywords(self, generate, _snapshot):
        generate.return_value = ["crm for startups"]
        resp = self._post({"brand_name": "Acme", "brand_url": "https://acme.com"})
        self.assertEqual(resp.status_code, 200, resp.content)
        self.assertEqual(resp.json(), {"keywords": ["crm for startups"]})
        self.assertEqual(generate.call_args.kwargs["page_content"], "page text")

    @patch("apps.analyzer.views.keywords.site_snapshot", return_value=("", ""))
    @patch("apps.analyzer.pipeline.brand_keywords.generate_brand_keywords", side_effect=RuntimeError)
    def test_a_failure_is_an_empty_list_not_an_error(self, _generate, _snapshot):
        resp = self._post({"brand_name": "Acme", "brand_url": "https://acme.com"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json(), {"keywords": []})
