"""Conversions (epic Feature 6): add to cart, checkout and purchase, credited through
their visit, deduped by a hashed order id, and summed for Shopping > Insights."""

import json
from decimal import Decimal
from unittest import mock
from uuid import uuid4

from django.test import override_settings

from apps.signals.management.commands.run_signals_rollup import rebuild_day
from apps.signals.models import TrackedConversion, TrackedDaily, TrackedVisit, TrackerSite
from apps.signals.tagging import placement_token, tag_link

from .test_tracker import OWNER, _Tracker


class _Conversions(_Tracker):
    def land(self, url="https://brand.co.uk/", referrer=""):
        page = self.event(url=url, referrer=referrer)
        self.post(page)
        return page["id"]

    def convert(self, pv, name="purchase", **kw):
        return self.post({"id": str(uuid4()), "type": "conversion", "name": name, "pv": pv, **kw})


class IngestTests(_Conversions):
    def test_a_purchase_is_stored_on_its_visit_without_the_order_id(self):
        pv = self.land()
        self.assertEqual(self.convert(pv, value=49.99, currency="gbp", order="T-1042").status_code, 204)
        c = TrackedConversion.objects.get()
        self.assertEqual(
            (c.kind, c.value, c.currency, c.visit_id),
            ("purchase", Decimal("49.99"), "GBP", TrackedVisit.objects.get().id),
        )
        self.assertNotIn("T-1042", json.dumps(list(TrackedConversion.objects.values()), default=str))
        self.assertEqual(len(c.order_hash), 64)

    def test_a_reloaded_thank_you_page_counts_once(self):
        pv = self.land()
        self.convert(pv, value=20, order="T-1")
        self.convert(pv, value=20, order="T-1")
        self.convert(pv, value=5)  # no order id: can't be deduped, counted
        self.assertEqual(TrackedConversion.objects.count(), 2)

    def test_bad_conversions_are_refused(self):
        pv = self.land()
        for bad in (
            {"name": "refund"},
            {"value": -1},
            {"value": 2_000_000},
            {"currency": "pounds"},
            {"name": None},
        ):
            with self.subTest(bad=bad):
                body = {"name": "purchase", **bad}
                self.assertEqual(self.convert(pv, **body).status_code, 400)
        self.assertFalse(TrackedConversion.objects.exists())

    def test_without_a_known_page_it_joins_the_open_visit(self):
        self.land()
        self.convert(None, name="cart", value=10)
        self.assertEqual(TrackedConversion.objects.get().visit, TrackedVisit.objects.get())


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class LedgerAndSalesTests(_Conversions):
    def get(self, path, email=OWNER):
        with mock.patch("core.auth.identity.verified_email", return_value=email):
            return self.client.get(path)

    def sale_through_backlink(self):
        task = self.satellite_task()
        url = tag_link(
            "https://brand.co.uk/",
            token=placement_token("growth_task", task.id),
            source_site="https://pacelab.io",
        )
        pv = self.land(url=url)
        self.convert(pv, name="cart", value=60)
        self.convert(pv, name="checkout", value=60)
        self.convert(pv, value=60, currency="GBP", order="A1")
        self.convert(pv, value=40, currency="EUR", order="A2")  # another currency: an order, not revenue
        return task

    def test_backlink_actions_get_their_orders_and_revenue(self):
        task = self.sale_through_backlink()
        actions = self.get(f"/api/signals/runs/s/{self.run.slug}/actions/").json()["actions"]
        traffic = next(a for a in actions if a["id"] == f"growth_task:{task.id}")["traffic"]
        self.assertEqual((traffic["carts"], traffic["orders"], traffic["revenue"]), (1, 2, 60.0))

    def test_shopping_insights_totals_funnel_sources_and_actions(self):
        task = self.sale_through_backlink()
        sales = self.get(f"/api/signals/runs/s/{self.run.slug}/sales/").json()["sales"]
        totals = sales["totals"]
        self.assertEqual(
            (totals["carts"], totals["checkouts"], totals["orders"], totals["revenue"]), (1, 1, 2, 60.0)
        )
        self.assertEqual(sales["currency"], "GBP")
        self.assertEqual(sales["other_currency_orders"], 1)
        self.assertEqual([s["step"] for s in sales["funnel"]], ["Visits", "Add to cart", "Checkout", "Order"])
        self.assertEqual(sales["funnel"][3]["visits"], 1)
        top = sales["by_source"][0]
        self.assertEqual((top["source"], top["orders"], top["revenue"]), ("placement", 2, 60.0))
        self.assertEqual(sales["top_actions"][0]["action_id"], f"growth_task:{task.id}")
        self.assertEqual(sales["top_actions"][0]["title"], "Carbon plates")

    def test_no_tracker_means_no_numbers_and_another_brand_gets_404(self):
        TrackerSite.objects.filter(pk=self.site.pk).update(first_event_at=None)
        self.assertIsNone(self.get(f"/api/signals/runs/s/{self.run.slug}/sales/").json()["sales"])
        self.assertEqual(
            self.get(f"/api/signals/runs/s/{self.run.slug}/sales/", "x@evil.com").status_code, 404
        )

    def test_the_rollup_keeps_commerce_after_raw_visits_expire(self):
        self.sale_through_backlink()
        rebuild_day(self.site, TrackedVisit.objects.get().started_at.date())
        row = TrackedDaily.objects.get(source="placement")
        self.assertEqual((row.carts, row.checkouts, row.orders, row.revenue), (1, 1, 2, Decimal("60.00")))
