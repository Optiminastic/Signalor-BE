"""Server-side tracking for Next.js (epic Feature 6b): visits and crawler hits from the
site's middleware, verified orders from its server, and no double counting with the
browser script."""

import json
from decimal import Decimal
from unittest import mock
from uuid import uuid4

from django.core.management import call_command
from django.test import override_settings

from apps.analyzer.models import CrawlerHit
from apps.signals.collect.server import server_token, site_for_token
from apps.signals.models import TrackedConversion, TrackedPageview, TrackedVisit, TrackerSite

from .test_tracker import CHROME, IP, OWNER, _Tracker


class _Server(_Tracker):
    def server(self, *events, token=None, raw=None):
        body = raw if raw is not None else json.dumps({"events": list(events)})
        auth = f"Bearer {token if token is not None else server_token(self.site)}"
        return self.client.post(
            "/api/signals/server/collect/", body, content_type="application/json", HTTP_AUTHORIZATION=auth
        )

    def page(self, **kw):
        return {
            "type": "pageview",
            "url": "https://brand.co.uk/",
            "referrer": "",
            "ip": IP,
            "ua": CHROME,
            **kw,
        }


class TokenTests(_Server):
    def test_the_token_names_its_site_and_dies_on_rotation(self):
        token = server_token(self.site)
        self.assertEqual(site_for_token(token), self.site)
        self.assertIsNone(site_for_token(token[:-2] + "xx"))
        call_command("signals_rotate_key", str(self.org.id), stdout=mock.MagicMock())
        self.assertIsNone(site_for_token(token))

    def test_bad_tokens_get_401_and_bad_bodies_400(self):
        self.assertEqual(self.server(self.page(), token="nope").status_code, 401)
        self.assertEqual(self.server(raw="not json").status_code, 400)
        self.assertEqual(self.server({"type": "order", "value": -5}).status_code, 400)
        self.assertFalse(TrackedVisit.objects.exists())


class ServerPageviewTests(_Server):
    def test_a_server_pageview_opens_a_visit_credited_from_its_referrer(self):
        self.assertEqual(self.server(self.page(referrer="https://chatgpt.com/")).status_code, 204)
        visit = TrackedVisit.objects.get()
        self.assertEqual((visit.source, visit.source_detail, visit.pageviews), ("ai", "ChatGPT", 1))
        self.site.refresh_from_db()
        self.assertIsNotNone(self.site.server_pageviews_at)
        self.assertNotIn(IP, json.dumps(list(TrackedVisit.objects.values()), default=str))

    def test_bots_are_dropped_from_pageviews_and_ai_bots_stored_as_crawler_hits(self):
        self.server(self.page(ua="Mozilla/5.0 (compatible; bingbot/2.0)"))
        self.server({"type": "crawler", "path": "/pricing", "ua": "Mozilla/5.0 (compatible; GPTBot/1.2)"})
        self.assertFalse(TrackedVisit.objects.exists())
        self.assertEqual(CrawlerHit.objects.get().bot, "gptbot")

    def test_the_browser_pageview_joins_the_server_one_instead_of_counting_twice(self):
        self.server(self.page(url="https://brand.co.uk/trail"))
        browser_id = str(uuid4())
        self.post(self.event(id=browser_id, url="https://brand.co.uk/trail"))
        self.assertEqual(TrackedPageview.objects.count(), 1)
        self.assertEqual(TrackedVisit.objects.get().pageviews, 1)
        self.post({"id": str(uuid4()), "type": "engage", "pv": browser_id, "seconds": 40, "scroll": 70})
        page = TrackedPageview.objects.get()
        self.assertEqual((str(page.alias_id), page.seconds_visible, page.max_scroll), (browser_id, 40, 70))


class ServerOrderTests(_Server):
    def order(self, **kw):
        return {
            "type": "order",
            "order_id": "T-9",
            "value": 120,
            "currency": "GBP",
            "ip": IP,
            "ua": CHROME,
            **kw,
        }

    def test_a_server_order_is_verified_and_credited_to_the_shoppers_visit(self):
        self.server(self.page(referrer="https://www.perplexity.ai/"))
        self.server(self.order())
        c = TrackedConversion.objects.get()
        self.assertTrue(c.verified)
        self.assertEqual((c.value, c.visit.source_detail), (Decimal("120.00"), "Perplexity"))

    def test_it_upgrades_a_browser_reported_order_and_counts_once(self):
        pv = self.event()
        self.post(pv)
        self.post(
            {
                "id": str(uuid4()),
                "type": "conversion",
                "name": "purchase",
                "pv": pv["id"],
                "value": 99,
                "order": "T-9",
            }
        )
        self.server(self.order())
        self.server(self.order())
        c = TrackedConversion.objects.get()
        self.assertEqual((c.verified, c.value), (True, Decimal("120.00")))

    def test_an_order_without_a_visit_today_is_still_counted_as_direct(self):
        self.server(self.order())
        self.assertEqual(TrackedConversion.objects.get().visit.source, "direct")


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class SettingsAndSalesTests(_Server):
    def get(self, path):
        with mock.patch("core.auth.identity.verified_email", return_value=OWNER):
            return self.client.get(path).json()

    def test_the_owner_sees_the_server_token_and_shopping_shows_verified_totals(self):
        settings = self.get(f"/api/signals/runs/s/{self.run.slug}/tracker/")
        self.assertEqual(settings["server_token"], server_token(self.site))
        self.assertTrue(settings["server_collect_url"].endswith("/api/signals/server/collect/"))
        self.server(self.page())
        self.server(
            {"type": "order", "order_id": "A", "value": 50, "currency": "GBP", "ip": IP, "ua": CHROME}
        )
        TrackerSite.objects.filter(pk=self.site.pk).update(first_event_at=self.site.created_at)
        totals = self.get(f"/api/signals/runs/s/{self.run.slug}/sales/")["sales"]["totals"]
        self.assertEqual(
            (totals["orders"], totals["verified_orders"], totals["verified_revenue"]), (1, 1, 50.0)
        )
