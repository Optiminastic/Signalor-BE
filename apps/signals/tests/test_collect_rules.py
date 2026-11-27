"""Attribution, privacy and payload rules, without a database."""

import json
from datetime import date
from uuid import uuid4

from django.test import SimpleTestCase

from apps.signals.collect import payload, privacy
from apps.signals.collect.sources import attribute
from apps.signals.tagging import placement_token, tag_link

SITE = "brand.co.uk"
BACKLINKS = {"healthyfeetblog.com": "growth_task:3"}


def tagged(task_id: int) -> str:
    return tag_link(
        "https://brand.co.uk/trail",
        token=placement_token("growth_task", task_id),
        source_site="https://pacelab.io",
    )


class AttributionTests(SimpleTestCase):
    def test_a_signed_tag_wins_over_the_referrer(self):
        a = attribute(tagged(8), "https://healthyfeetblog.com/", SITE, BACKLINKS)
        self.assertEqual((a.source, a.action_id, a.tagged), ("placement", "growth_task:8", True))

    def test_a_forged_tag_falls_back_to_the_referrer(self):
        forged = "https://brand.co.uk/trail?sg=gt8.forged"
        a = attribute(forged, "https://healthyfeetblog.com/", SITE, BACKLINKS)
        self.assertEqual((a.source, a.action_id, a.tagged), ("backlink", "growth_task:3", False))

    def test_ai_engines_by_referrer_or_utm_source(self):
        self.assertEqual(
            attribute("https://brand.co.uk/", "https://chatgpt.com/", SITE, {}).detail, "ChatGPT"
        )
        self.assertEqual(
            attribute("https://brand.co.uk/?utm_source=chatgpt.com", "", SITE, {}).detail, "ChatGPT"
        )
        self.assertEqual(
            attribute("https://brand.co.uk/", "https://www.perplexity.ai/search", SITE, {}).detail,
            "Perplexity",
        )

    def test_search_referral_direct_and_internal(self):
        self.assertEqual(
            attribute("https://brand.co.uk/", "https://www.google.co.uk/", SITE, {}).source, "search"
        )
        self.assertEqual(
            attribute("https://brand.co.uk/", "https://news.ycombinator.com/", SITE, {}).source, "referral"
        )
        self.assertEqual(attribute("https://brand.co.uk/", "", SITE, {}).source, "direct")
        self.assertEqual(
            attribute("https://brand.co.uk/b", "https://www.brand.co.uk/a", SITE, {}).source, "direct"
        )


class PrivacyTests(SimpleTestCase):
    def test_the_hash_changes_with_the_daily_salt_and_holds_no_raw_data(self):
        a = privacy.visitor_hash("salt-1", 1, "203.0.113.9", "Mozilla/5.0")
        b = privacy.visitor_hash("salt-2", 1, "203.0.113.9", "Mozilla/5.0")
        self.assertNotEqual(a, b)
        self.assertNotIn("203.0.113.9", a)
        self.assertEqual(len(a), 64)

    def test_the_salt_is_stable_within_a_day(self):
        self.assertEqual(privacy.daily_salt(date(2026, 11, 27)), privacy.daily_salt(date(2026, 11, 27)))
        self.assertNotEqual(privacy.daily_salt(date(2026, 11, 27)), privacy.daily_salt(date(2026, 11, 28)))

    def test_bots_and_devices(self):
        self.assertTrue(privacy.is_bot("Mozilla/5.0 (compatible; GPTBot/1.2)"))
        self.assertTrue(privacy.is_bot("HeadlessChrome/120"))
        self.assertTrue(privacy.is_bot(""))
        iphone = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0) AppleWebKit/605 Version/17.0 Mobile Safari/604.1"
        self.assertFalse(privacy.is_bot(iphone))
        self.assertEqual((privacy.device(iphone), privacy.browser(iphone)), ("mobile", "Safari"))

    def test_country_only_from_a_clean_two_letter_code(self):
        self.assertEqual(privacy.country("gb"), "GB")
        self.assertEqual(privacy.country("XX"), "")
        self.assertEqual(privacy.country("<script>"), "")


class PayloadTests(SimpleTestCase):
    def body(self, **event):
        return json.dumps(
            {"site": "abcd1234", "events": [{"id": str(uuid4()), "type": "pageview", **event}]}
        ).encode()

    def test_a_valid_batch_parses(self):
        batch = payload.parse_batch(self.body(url="https://brand.co.uk/", referrer="https://chatgpt.com/"))
        self.assertEqual(batch.events[0].type, "pageview")

    def test_bad_input_is_refused(self):
        for bad in (
            b"not json",
            self.body(url="javascript:alert(1)"),
            self.body(type="purchase"),
            self.body(scroll=500),
            json.dumps({"site": "abcd1234", "events": []}).encode(),
            b"x" * (payload.MAX_BODY_BYTES + 1),
        ):
            with self.subTest(bad=bad[:40]), self.assertRaises(payload.BadPayload):
                payload.parse_batch(bad)

    def test_too_many_events_are_refused(self):
        events = [{"id": str(uuid4()), "type": "pageview"} for _ in range(payload.MAX_EVENTS + 1)]
        with self.assertRaises(payload.BadPayload):
            payload.parse_batch(json.dumps({"site": "abcd1234", "events": events}).encode())
