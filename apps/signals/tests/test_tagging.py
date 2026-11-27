"""Placement tags: added cleanly to any link, and impossible to forge."""

from urllib.parse import parse_qs, urlparse

from django.test import SimpleTestCase

from apps.signals import tagging


def params(url: str) -> dict[str, list[str]]:
    return parse_qs(urlparse(url).query)


class PlacementTokenTests(SimpleTestCase):
    def test_round_trips_to_the_ledger_action_id(self):
        token = tagging.placement_token("growth_task", 812)
        self.assertTrue(token.startswith("gt812."))
        self.assertEqual(tagging.resolve_placement(token), "growth_task:812")

    def test_tampered_forged_or_garbage_tokens_resolve_to_nothing(self):
        token = tagging.placement_token("growth_task", 812)
        self.assertIsNone(tagging.resolve_placement(token.replace("gt812", "gt813")))
        self.assertIsNone(tagging.resolve_placement("gt999.not-a-signature"))
        self.assertIsNone(tagging.resolve_placement(""))

    def test_unknown_sources_are_refused(self):
        with self.assertRaises(ValueError):
            tagging.placement_token("auto_fix", 1)


class TagLinkTests(SimpleTestCase):
    def setUp(self):
        self.token = tagging.placement_token("growth_task", 7)

    def test_adds_utms_and_the_placement(self):
        url = tagging.tag_link(
            "https://brand.co.uk/trail", token=self.token, source_site="https://www.betterversus.com"
        )
        self.assertTrue(url.startswith("https://brand.co.uk/trail?"))
        q = params(url)
        self.assertEqual(q["utm_source"], ["betterversus.com"])
        self.assertEqual(q["utm_medium"], ["referral"])
        self.assertEqual(q["utm_campaign"], ["signalor"])
        self.assertEqual(tagging.resolve_placement(q["sg"][0]), "growth_task:7")

    def test_keeps_the_links_own_query_fragment_and_utms(self):
        url = tagging.tag_link(
            "https://brand.co.uk/p?ref=x&utm_source=newsletter#reviews",
            token=self.token,
            source_site="https://a.com",
        )
        q = params(url)
        self.assertEqual(q["ref"], ["x"])
        self.assertEqual(q["utm_source"], ["newsletter"])
        self.assertTrue(url.endswith("#reviews"))

    def test_tagging_twice_keeps_one_tag(self):
        once = tagging.tag_link("https://brand.co.uk", token=self.token, source_site="https://a.com")
        twice = tagging.tag_link(once, token=self.token, source_site="https://a.com")
        self.assertEqual(params(twice)["sg"], [self.token])

    def test_empty_link_stays_empty(self):
        self.assertEqual(tagging.tag_link("", token=self.token, source_site="https://a.com"), "")
