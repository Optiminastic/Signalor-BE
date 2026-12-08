"""Backlinks: vendors, domains per vendor with cost and price, orders, export."""

from datetime import timedelta
from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import User
from apps.admin_console.models import AdminAuditLog
from apps.admin_console.services import backlink_metrics
from apps.admin_console.services.tokens import issue_token
from apps.analyzer.models import AnalysisRun, PromptCitation, PromptResult, PromptTrack
from apps.analyzer.models.backlinks import BacklinkOrder, BacklinkProduct, BacklinkProvider, BacklinkSnapshot
from apps.organizations.models import Organization

S = BacklinkOrder.Status


class BacklinksTests(TestCase):
    def setUp(self):
        staff = User.objects.create_user(
            username="ops", email="ops@optiminastic.com", password="x" * 12, is_staff=True
        )
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")
        self.fatjoe = BacklinkProvider.objects.create(slug="fatjoe", display_name="FATJOE")
        self.budget = BacklinkProvider.objects.create(
            slug="budget_links", display_name="BudgetLinks", is_enabled=False
        )
        self.techblog = self._domain(self.fatjoe, "techblog.com", 10000, 15000, da=60, lead=7)
        self.newsy = self._domain(self.fatjoe, "newsy.io", 20000, 22000, da=40)
        self.cheap = self._domain(self.budget, "cheap.net", 2000, 4500, link_type="citation")

    def _domain(self, vendor, domain, wholesale, retail, *, da=None, lead=7, link_type="guest_post"):
        return BacklinkProduct.objects.create(
            provider=vendor,
            sku=domain,
            domain=domain,
            link_type=link_type,
            domain_authority=da,
            wholesale_price_cents=wholesale,
            retail_price_cents=retail,
            currency="USD",
            lead_time_days=lead,
        )

    def _order(self, product, status, *, ago=timedelta(days=1), ordered_ago=None):
        o = BacklinkOrder.objects.create(
            provider=product.provider,
            product=product,
            user_email="buyer@acme.com",
            target_url="https://acme.com",
            anchor_text="acme",
            status=status,
            price_cents=product.retail_price_cents,
            currency=product.currency,
            ordered_at=timezone.now() - (ordered_ago or ago),
        )
        BacklinkOrder.objects.filter(pk=o.pk).update(created_at=timezone.now() - ago)
        return o

    def test_needs_a_console_token(self):
        for name in ("admin_console:backlinks", "admin_console:backlink-domains"):
            self.assertIn(APIClient().get(reverse(name)).status_code, (401, 403))

    def test_customer_accounts_are_refused(self):
        user = User.objects.create_user(username="cust", email="c@acme.com", password="x" * 12)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(user)}")
        self.assertIn(c.get(reverse("admin_console:backlinks")).status_code, (401, 403))

    def test_vendor_totals_count_only_orders_that_paid_the_vendor(self):
        self._order(self.techblog, S.DELIVERED)
        self._order(self.techblog, S.QUEUED)
        self._order(self.newsy, S.REFUNDED)
        self._order(self.newsy, S.PENDING_PAYMENT)
        self._order(self.techblog, S.DELIVERED, ago=timedelta(days=200))  # outside 90d
        data = self.client.get(reverse("admin_console:backlinks"), {"days": 90}).json()
        fatjoe = next(v for v in data["vendors"] if v["slug"] == "fatjoe")
        self.assertEqual((fatjoe["domains"], fatjoe["orders"], fatjoe["paid_orders"]), (2, 4, 2))
        self.assertEqual((fatjoe["wholesale_min"], fatjoe["wholesale_max"]), (100.0, 200.0))
        # 2 x $150 revenue, 2 x $100 est. cost, at 0.79 USD->GBP.
        self.assertAlmostEqual(fatjoe["revenue_gbp"], 237.0)
        self.assertAlmostEqual(fatjoe["spend_gbp"], 158.0)
        self.assertAlmostEqual(fatjoe["margin_pct"], 33.3)
        budget = next(v for v in data["vendors"] if v["slug"] == "budget_links")
        self.assertFalse(budget["enabled"])
        self.assertEqual(data["totals"]["domains"], 3)
        self.assertEqual(len(data["recent_orders"]), 4)

    def test_open_order_past_lead_time_is_stuck(self):
        self._order(self.techblog, S.IN_PROGRESS, ago=timedelta(days=20))  # 7d lead + 7d grace
        self._order(self.newsy, S.QUEUED, ago=timedelta(days=3))
        self._order(self.newsy, S.DELIVERED, ago=timedelta(days=30))
        data = self.client.get(reverse("admin_console:backlinks")).json()
        self.assertEqual(data["totals"]["open_orders"], 2)
        self.assertEqual([o["domain"] for o in data["stuck"]], ["techblog.com"])

    def test_bad_window_is_rejected(self):
        self.assertEqual(self.client.get(reverse("admin_console:backlinks"), {"days": 7}).status_code, 400)

    def test_domains_filter_sort_and_margin(self):
        self._order(self.techblog, S.DELIVERED)
        url = reverse("admin_console:backlink-domains")
        rows = self.client.get(url, {"vendor": "fatjoe"}).json()["results"]
        self.assertEqual([r["domain"] for r in rows], ["techblog.com", "newsy.io"])  # by margin desc
        self.assertEqual((rows[0]["margin"], rows[0]["margin_pct"], rows[0]["orders"]), (50.0, 33.3, 1))
        rows = self.client.get(url, {"sort": "wholesale", "order": "asc"}).json()["results"]
        self.assertEqual(rows[0]["domain"], "cheap.net")
        data = self.client.get(url, {"q": "NEWS", "link_type": "guest_post"}).json()
        self.assertEqual((data["count"], data["results"][0]["domain"]), (1, "newsy.io"))
        self.assertEqual({v["slug"] for v in data["vendors"]}, {"fatjoe", "budget_links"})

    def test_domains_are_paginated(self):
        data = self.client.get(reverse("admin_console:backlink-domains"), {"page_size": 2, "page": 2}).json()
        self.assertEqual((data["count"], len(data["results"])), (3, 1))

    def test_csv_export(self):
        res = self.client.get(
            reverse("admin_console:export", kwargs={"dataset": "backlinks"}), {"vendor": "budget_links"}
        )
        self.assertEqual(res.status_code, 200)
        body = b"".join(res.streaming_content).decode() if res.streaming else res.content.decode()
        lines = [line for line in body.splitlines() if line]
        self.assertTrue(lines[0].startswith("vendor,domain"))
        self.assertEqual(len(lines), 2)
        self.assertIn("cheap.net", lines[1])


def _fake_metrics(domains):
    return {
        d: {"referring_domains": 100 + i, "backlinks": 1000 + i, "rank": 500}
        for i, d in enumerate(sorted(domains))
    }


@override_settings(
    DATAFORSEO_LOGIN="login",
    DATAFORSEO_PASSWORD="pw",
    CACHES={
        "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "backlink-scores"}
    },
)
class BacklinkScoresTests(BacklinksTests):
    """DataForSEO strength, AI citations, cost per DA point, filters and the refresh."""

    def setUp(self):
        super().setUp()
        cache.delete(backlink_metrics.LOCK_KEY)
        self.techblog.niche_tags = ["Tech", "saas"]
        self.techblog.country = "US"
        self.techblog.save()
        self.newsy.do_follow = False
        self.newsy.country = "GB"
        self.newsy.niche_tags = ["news"]
        self.newsy.save()

    def test_none_of_these_run_unauthenticated(self):
        self.assertIn(
            APIClient().post(reverse("admin_console:backlink-metrics-refresh")).status_code, (401, 403)
        )

    def test_domain_shows_dataforseo_strength_and_ai_citations(self):
        BacklinkSnapshot.objects.create(
            domain="techblog.com", referring_domains=420, backlinks=9000, rank=610
        )
        org = Organization.objects.create(name="Acme", owner_email="o@acme.com")
        run = AnalysisRun.objects.create(url="https://acme.com", organization=org, brand_name="Acme")
        result = PromptResult.objects.create(
            prompt_track=PromptTrack.objects.create(analysis_run=run, prompt_text="p"), engine="chatgpt"
        )
        for d in ("techblog.com", "www.techblog.com", "other.com"):
            PromptCitation.objects.create(prompt_result=result, url=f"https://{d}/a", domain=d)
        rows = self.client.get(
            reverse("admin_console:backlink-domains"), {"vendor": "fatjoe", "sort": "ai_citations"}
        ).json()["results"]
        top = rows[0]
        self.assertEqual(top["domain"], "techblog.com")
        self.assertEqual(top["ai_citations"], 2)
        self.assertEqual((top["strength"]["referring_domains"], top["strength"]["rank"]), (420, 610))
        self.assertFalse(top["strength"]["stale"])
        self.assertEqual(top["cost_per_da"], 1.67)  # $100 / DA 60
        self.assertIsNone(rows[1]["strength"])
        self.assertEqual(rows[1]["ai_citations"], 0)

    def test_filters_by_country_niche_and_follow(self):
        url = reverse("admin_console:backlink-domains")
        self.assertEqual(
            [r["domain"] for r in self.client.get(url, {"country": "us"}).json()["results"]], ["techblog.com"]
        )
        self.assertEqual(
            [r["domain"] for r in self.client.get(url, {"niche": "tech"}).json()["results"]], ["techblog.com"]
        )
        self.assertEqual(
            [r["domain"] for r in self.client.get(url, {"follow": "nofollow"}).json()["results"]],
            ["newsy.io"],
        )
        data = self.client.get(url, {"vendor": "fatjoe"}).json()
        self.assertEqual([c["value"] for c in data["countries"]], ["GB", "US"])
        self.assertIn("saas", [n["value"] for n in data["niches"]])

    def test_value_sort_is_cheapest_per_da_point_first(self):
        rows = self.client.get(
            reverse("admin_console:backlink-domains"), {"vendor": "fatjoe", "sort": "value"}
        ).json()["results"]
        self.assertEqual([r["domain"] for r in rows], ["techblog.com", "newsy.io"])  # 1.67 vs 5.00 per point

    def test_coverage_counts_fresh_and_stale(self):
        BacklinkSnapshot.objects.create(domain="techblog.com")
        BacklinkSnapshot.objects.create(domain="newsy.io")
        BacklinkSnapshot.objects.filter(domain="newsy.io").update(
            fetched_at=timezone.now() - timedelta(days=30)
        )
        m = self.client.get(reverse("admin_console:backlink-domains"), {"vendor": "fatjoe"}).json()["metrics"]
        self.assertEqual((m["domains"], m["fresh"], m["stale"], m["configured"]), (2, 1, 1, True))

    @patch("apps.admin_console.services.backlink_metrics.fetch_domain_metrics", side_effect=_fake_metrics)
    def test_refresh_only_sends_stale_domains_in_batches(self, fetch):
        BacklinkSnapshot.objects.create(domain="techblog.com", referring_domains=1)
        with patch.object(backlink_metrics, "BATCH_SIZE", 1):
            result = backlink_metrics.refresh()
        sent = sorted(d for call in fetch.call_args_list for d in call.args[0])
        self.assertEqual(sent, ["cheap.net", "newsy.io"])
        self.assertEqual(fetch.call_count, 2)
        self.assertEqual((result["checked"], result["already_fresh"], result["remaining"]), (2, 1, 0))
        self.assertEqual(BacklinkSnapshot.objects.get(domain="techblog.com").referring_domains, 1)
        self.assertFalse(backlink_metrics.is_running())

    @patch("apps.admin_console.services.backlink_metrics.fetch_domain_metrics", side_effect=_fake_metrics)
    def test_refresh_respects_the_per_run_limit(self, fetch):
        result = backlink_metrics.refresh(limit=1)
        self.assertEqual((result["checked"], result["remaining"]), (1, 2))

    def test_refresh_endpoint_starts_in_background_and_is_audited(self):
        with patch.object(backlink_metrics.threading, "Thread") as thread:
            res = self.client.post(
                reverse("admin_console:backlink-metrics-refresh"), {"vendor": "fatjoe"}, format="json"
            )
        self.assertEqual(res.status_code, 202)
        self.assertEqual(res.json()["pending"], 2)
        thread.return_value.start.assert_called_once()
        self.assertTrue(
            AdminAuditLog.objects.filter(action="backlink_metrics_refreshed", target="fatjoe").exists()
        )
        # The lock is held until the (mocked) thread would finish: a second click is refused.
        self.assertEqual(
            self.client.post(
                reverse("admin_console:backlink-metrics-refresh"), {}, format="json"
            ).status_code,
            409,
        )

    def test_refresh_rejects_unknown_vendor(self):
        res = self.client.post(
            reverse("admin_console:backlink-metrics-refresh"), {"vendor": "nope"}, format="json"
        )
        self.assertEqual(res.status_code, 400)

    @override_settings(DATAFORSEO_LOGIN="", DATAFORSEO_PASSWORD="")
    def test_refresh_without_credentials_says_so(self):
        res = self.client.post(reverse("admin_console:backlink-metrics-refresh"), {}, format="json")
        self.assertEqual(res.status_code, 503)
        self.assertFalse(backlink_metrics.is_running())

    def test_customers_cannot_refresh(self):
        user = User.objects.create_user(username="cust2", email="c2@acme.com", password="x" * 12)
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(user)}")
        self.assertIn(
            c.post(reverse("admin_console:backlink-metrics-refresh"), {}, format="json").status_code,
            (401, 403),
        )

    @patch("apps.admin_console.services.backlink_metrics.fetch_domain_metrics", side_effect=_fake_metrics)
    def test_export_has_the_new_columns(self, _fetch):
        backlink_metrics.refresh()
        res = self.client.get(
            reverse("admin_console:export", kwargs={"dataset": "backlinks"}), {"vendor": "budget_links"}
        )
        body = b"".join(res.streaming_content).decode() if res.streaming else res.content.decode()
        header, row = [line for line in body.splitlines() if line][:2]
        self.assertIn("referring_domains", header)
        self.assertIn("ai_citations", header)
        self.assertIn("100", row)
