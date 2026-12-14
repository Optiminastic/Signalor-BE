"""Tests for POST /api/enterprise/lead/ (public Contact sales form) and its spam checks."""

from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APIClient

from config.settings.base import REST_FRAMEWORK as BASE_REST_FRAMEWORK
from core.permissions.throttling import LeadFormThrottle

from .lead_checks import count_links, is_bot_submission, looks_like_spam_text
from .models import EnterpriseLead

URL = "/api/enterprise/lead/"
BASE_RATES = BASE_REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"]
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}

VALID = {
    "brand_name": "Acme Inc.",
    "website": "acme.com",
    "email": "Ada@Acme.com",
    "team_size": "11-50",
    "prompts_required": 100,
    "brands_count": 5,
    "support_level": "managed",
    "preferred_currency": "GBP",
    "current_investment": "An agency at about £3k a month.",
    "ai_engines": ["chatgpt", "gemini"],
    "company_url": "",
    "elapsed_ms": 25_000,
}


@patch("apps.accounts.enterprise.EmailMessage")
class EnterpriseLeadCreateTests(TestCase):
    def setUp(self):
        self.client = APIClient()

    def post(self, **overrides):
        return self.client.post(URL, {**VALID, **overrides}, format="json")

    def test_valid_lead_is_saved_and_emailed(self, mock_email):
        res = self.post()
        self.assertEqual(res.status_code, 201, res.data)
        lead = EnterpriseLead.objects.get()
        self.assertEqual(res.data, {"ok": True, "id": lead.id})
        self.assertEqual(lead.email, "ada@acme.com")
        self.assertEqual(lead.website, "https://acme.com")
        self.assertEqual(lead.ai_engines, ["chatgpt", "gemini"])
        mock_email.return_value.send.assert_called_once()

    def test_optional_fields_can_be_blank(self, _):
        res = self.post(
            team_size="",
            prompts_required=None,
            brands_count=None,
            support_level="",
            current_investment="",
            ai_engines=[],
        )
        self.assertEqual(res.status_code, 201, res.data)

    def test_rejects_invalid_fields(self, mock_email):
        cases = {
            "brand_name": ["", "a", "https://spam.example", "<b>x</b>", "12345", "x" * 101],
            "website": ["", "asdf", "http://127.0.0.1", "ftp://acme.com"],
            "email": ["", "not-an-email", "bot@mailinator.com"],
            "team_size": ["lots", "11–50 http://x.y"],
            "prompts_required": [0, -5, 100_001],
            "brands_count": [0, 10_001],
            "support_level": ["vip"],
            "preferred_currency": ["BTC"],
            "ai_engines": [["chatgpt", "spam"]],
            "current_investment": ["see http://a.com and http://b.com", "<a href=x>x</a>"],
        }
        for field, values in cases.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    res = self.post(**{field: value})
                    self.assertEqual(res.status_code, 400, res.data)
                    self.assertIn(field, res.data)
        self.assertFalse(EnterpriseLead.objects.exists())
        mock_email.return_value.send.assert_not_called()

    def test_one_link_in_investment_is_allowed(self, _):
        res = self.post(current_investment="We use https://agency.example today.")
        self.assertEqual(res.status_code, 201, res.data)

    def test_bot_submissions_look_accepted_but_are_dropped(self, mock_email):
        bots = [
            {"company_url": "http://spam.example"},
            {"elapsed_ms": 800},
            {"elapsed_ms": "soon"},
        ]
        for overrides in bots:
            with self.subTest(overrides=overrides):
                res = self.post(**overrides)
                self.assertEqual(res.status_code, 201)
                self.assertEqual(res.data, {"ok": True, "id": 0})
        missing = {k: v for k, v in VALID.items() if k != "elapsed_ms"}
        self.assertEqual(self.client.post(URL, missing, format="json").data["id"], 0)
        self.assertFalse(EnterpriseLead.objects.exists())
        mock_email.return_value.send.assert_not_called()

    def test_repeat_email_within_a_day_is_dropped(self, mock_email):
        self.assertEqual(self.post().status_code, 201)
        res = self.post(email="ADA@acme.com", brand_name="Acme Two")
        self.assertEqual(res.data, {"ok": True, "id": 0})
        self.assertEqual(EnterpriseLead.objects.count(), 1)
        mock_email.return_value.send.assert_called_once()

    def test_repeat_email_after_a_day_is_saved(self, _):
        self.post()
        EnterpriseLead.objects.update(created_at=timezone.now() - timedelta(hours=25))
        self.assertNotEqual(self.post().data["id"], 0)
        self.assertEqual(EnterpriseLead.objects.count(), 2)

    def test_server_owned_fields_are_ignored(self, _):
        self.post(status="won", created_at="2000-01-01T00:00:00Z")
        lead = EnterpriseLead.objects.get()
        self.assertEqual(lead.status, EnterpriseLead.Status.NEW)
        self.assertGreater(lead.created_at.year, 2000)

    # development/test settings null every throttle rate, so pin the production
    # lead_form rate on the class for this test.
    @override_settings(CACHES=LOCMEM)
    @patch.object(LeadFormThrottle, "THROTTLE_RATES", {"lead_form": BASE_RATES["lead_form"]})
    def test_rate_limited_per_ip(self, _):
        cache.clear()
        codes = [self.post(email=f"user{i}@acme.com").status_code for i in range(6)]
        self.assertEqual(codes[:5], [201] * 5)
        self.assertEqual(codes[5], 429)
        cache.clear()


class LeadCheckHelperTests(TestCase):
    def test_spam_text(self):
        self.assertFalse(looks_like_spam_text("Acme & Sons Ltd."))
        for bad in ("visit www.spam.example", "http://x.y", "<script>", "[url=x]"):
            self.assertTrue(looks_like_spam_text(bad), bad)

    def test_count_links(self):
        self.assertEqual(count_links("none here"), 0)
        self.assertEqual(count_links("http://a.com and www.b.com"), 2)

    def test_is_bot_submission(self):
        self.assertFalse(is_bot_submission({"elapsed_ms": 3000}))
        self.assertTrue(is_bot_submission({"elapsed_ms": 2999}))
        self.assertTrue(is_bot_submission({}))
        self.assertTrue(is_bot_submission({"elapsed_ms": 9000, "company_url": "x"}))
