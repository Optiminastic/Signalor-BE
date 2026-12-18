"""Backlink marketplace: listing, credit-paid orders, refunds, Citation Gaps offers, access."""

from unittest.mock import patch

from django.core.cache import cache
from django.test import TestCase, override_settings

from apps.accounts import credits
from apps.analyzer.models import (
    AnalysisRun,
    BacklinkOrder,
    BacklinkProduct,
    BacklinkProvider,
    Competitor,
    PromptCitation,
    PromptResult,
    PromptTrack,
)
from apps.analyzer.services import citation_gaps, marketplace
from apps.organizations.models import Organization

OWNER = "owner@acme.com"
LOCMEM = {
    "default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "marketplace-tests"}
}
PRICES = {"CREDIT_VALUE_INR": 0.40, "CREDIT_FX_TO_INR": {"INR": 1.0, "USD": 85.0}}


def _product(provider, domain, *, cents, currency="INR", da=50, niches=None, sku=None):
    return BacklinkProduct.objects.create(
        provider=provider,
        sku=sku or f"{provider.slug}-{domain}",
        domain=domain,
        retail_price_cents=cents,
        wholesale_price_cents=cents // 2,
        currency=currency,
        domain_authority=da,
        niche_tags=niches or [],
    )


def _as(email):
    from core.auth.jwt import VerifiedUser

    return patch(
        "rest_framework.request.Request.user",
        new_callable=lambda: property(lambda _self: VerifiedUser(email=email)),
    )


@override_settings(CACHES=LOCMEM, **PRICES)
class _Base(TestCase):
    def setUp(self):
        cache.clear()
        self.org = Organization.objects.create(name="Acme", owner_email=OWNER, url="https://acme.com")
        self.run = AnalysisRun.objects.create(
            url="https://acme.com", organization=self.org, email=OWNER, brand_name="Acme"
        )
        self.vendor_a = BacklinkProvider.objects.create(slug="vendor-a", display_name="Vendor A")
        self.vendor_b = BacklinkProvider.objects.create(slug="vendor-b", display_name="Vendor B")
        # Same domain from two vendors: customers see one row at the cheaper price.
        self.cheap = _product(
            self.vendor_a, "techblog.com", cents=400_000, da=70, niches=["Fashion"]
        )  # 10,000 cr
        _product(self.vendor_b, "www.TechBlog.com", cents=600_000, da=70)
        self.other = _product(self.vendor_b, "news.io", cents=200_000, da=40)  # 5,000 credits
        _product(self.vendor_a, "unpriced.com", cents=0)

    def url(self, path=""):
        return f"/api/analyzer/runs/s/{self.run.slug}/backlinks/marketplace/{path}"


class BrowseTests(_Base):
    def test_one_row_per_domain_at_the_cheapest_price_without_vendor_details(self):
        with _as(OWNER):
            body = self.client.get(self.url()).json()
        self.assertEqual(body["total"], 2)
        row = next(r for r in body["results"] if r["domain"] == "techblog.com")
        self.assertEqual(row["credits"], 10_000)
        self.assertEqual(row["id"], self.cheap.id)
        self.assertNotIn("provider", row)
        self.assertNotIn("wholesale_price_cents", str(body))
        self.assertNotIn("Vendor", str(body))

    def test_filters_sort_and_paging(self):
        with _as(OWNER):
            by_price = self.client.get(self.url(), {"sort": "price_low"}).json()["results"]
            self.assertEqual([r["domain"] for r in by_price], ["news.io", "techblog.com"])
            self.assertEqual(self.client.get(self.url(), {"max_credits": 6000}).json()["total"], 1)
            self.assertEqual(self.client.get(self.url(), {"niche": "fashion"}).json()["total"], 1)
            self.assertEqual(self.client.get(self.url(), {"q": "news"}).json()["total"], 1)
            page2 = self.client.get(self.url(), {"page": 2, "page_size": 1}).json()
        self.assertEqual((page2["total"], len(page2["results"])), (2, 1))

    def test_25_rows_a_page_by_default_and_50_on_request(self):
        with _as(OWNER):
            self.assertEqual(self.client.get(self.url()).json()["page_size"], 25)
            self.assertEqual(self.client.get(self.url(), {"page_size": 50}).json()["page_size"], 50)
            # Never more than 50, whatever the page asks for.
            self.assertEqual(self.client.get(self.url(), {"page_size": 500}).json()["page_size"], 50)

    def test_shows_the_brand_owners_balance(self):
        credits.adjust_by_staff(OWNER, 777, reason="test", actor="s@x.com")
        with _as(OWNER):
            self.assertEqual(self.client.get(self.url()).json()["balance"], 777)

    def test_a_verified_stranger_gets_404(self):
        with _as("stranger@example.com"):
            self.assertEqual(self.client.get(self.url()).status_code, 404)
            self.assertEqual(self.client.get(self.url("orders/")).status_code, 404)


class OrderTests(_Base):
    def _order(self, **overrides):
        body = {
            "product_id": self.cheap.id,
            "target_url": "https://acme.com/products/case",
            "anchor_text": "custom phone cases",
        }
        body.update(overrides)
        return self.client.post(self.url("orders/"), body, content_type="application/json")

    def test_an_order_holds_credits_from_the_brand_owners_wallet(self):
        credits.adjust_by_staff(OWNER, 15_000, reason="test", actor="s@x.com")
        with _as(OWNER):
            resp = self._order()
        self.assertEqual(resp.status_code, 201, resp.content)
        self.assertEqual(resp.json()["credits"], 10_000)
        self.assertEqual(resp.json()["status"], "queued")
        self.assertEqual(credits.balance(OWNER), 5_000)
        order = BacklinkOrder.objects.get()
        self.assertEqual((order.credits_charged, order.user_email), (10_000, OWNER))

    def test_not_enough_credits_is_402_and_creates_nothing(self):
        credits.adjust_by_staff(OWNER, 100, reason="test", actor="s@x.com")
        with _as(OWNER):
            resp = self._order()
        self.assertEqual(resp.status_code, 402)
        self.assertEqual(resp.json()["needed"], 10_000)
        self.assertFalse(BacklinkOrder.objects.exists())
        self.assertEqual(credits.balance(OWNER), 100)

    def test_the_link_must_point_at_the_brands_own_site(self):
        credits.adjust_by_staff(OWNER, 50_000, reason="test", actor="s@x.com")
        with _as(OWNER):
            self.assertEqual(self._order(target_url="https://someone-else.com/").status_code, 400)
            self.assertEqual(self._order(target_url="acme.com/no-scheme").status_code, 400)
            self.assertEqual(self._order(target_url="https://shop.acme.com/x").status_code, 201)
        self.assertEqual(BacklinkOrder.objects.count(), 1)

    def test_unpriced_or_unknown_products_cannot_be_ordered(self):
        unpriced = BacklinkProduct.objects.get(domain="unpriced.com")
        credits.adjust_by_staff(OWNER, 50_000, reason="test", actor="s@x.com")
        with _as(OWNER):
            self.assertEqual(self._order(product_id=unpriced.id).status_code, 400)
            self.assertEqual(self._order(product_id=999_999).status_code, 400)

    def test_an_unsigned_caller_cannot_spend_credits(self):
        credits.adjust_by_staff(OWNER, 50_000, reason="test", actor="s@x.com")
        resp = self._order()
        self.assertEqual(resp.status_code, 401)
        self.assertEqual(credits.balance(OWNER), 50_000)

    def test_a_verified_stranger_cannot_order_for_the_brand(self):
        credits.adjust_by_staff(OWNER, 50_000, reason="test", actor="s@x.com")
        with _as("stranger@example.com"):
            self.assertEqual(self._order().status_code, 404)
        self.assertEqual(credits.balance(OWNER), 50_000)

    def test_cancel_returns_the_credits_once(self):
        credits.adjust_by_staff(OWNER, 10_000, reason="test", actor="s@x.com")
        with _as(OWNER):
            order_id = self._order().json()["id"]
            resp = self.client.post(self.url(f"orders/{order_id}/cancel/"))
            self.assertEqual(resp.status_code, 200)
            self.assertTrue(resp.json()["credits_returned"])
            self.assertEqual(self.client.post(self.url(f"orders/{order_id}/cancel/")).status_code, 409)
        self.assertEqual(credits.balance(OWNER), 10_000)

    def test_an_order_rejected_by_staff_or_vendor_returns_the_credits(self):
        credits.adjust_by_staff(OWNER, 10_000, reason="test", actor="s@x.com")
        with _as(OWNER):
            order_id = self._order().json()["id"]
        order = BacklinkOrder.objects.get(id=order_id)
        order.status = BacklinkOrder.Status.REJECTED
        order.save(update_fields=["status"])
        order.save(update_fields=["status"])  # a repeated save does not refund twice
        self.assertEqual(credits.balance(OWNER), 10_000)

    def test_a_delivered_order_keeps_its_credits_and_shows_proof(self):
        credits.adjust_by_staff(OWNER, 10_000, reason="test", actor="s@x.com")
        with _as(OWNER):
            order_id = self._order().json()["id"]
        order = BacklinkOrder.objects.get(id=order_id)
        order.status, order.proof_url = BacklinkOrder.Status.DELIVERED, "https://techblog.com/post"
        order.save(update_fields=["status", "proof_url"])
        with _as(OWNER):
            row = self.client.get(self.url("orders/")).json()["orders"][0]
        self.assertEqual((row["status_label"], row["proof_url"]), ("Delivered", "https://techblog.com/post"))
        self.assertFalse(row["can_cancel"])
        self.assertEqual(credits.balance(OWNER), 0)


@override_settings(**PRICES)
class CitationGapOfferTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", owner_email=OWNER, url="https://acme.com")
        self.run = AnalysisRun.objects.create(
            url="https://acme.com", organization=self.org, brand_name="Acme"
        )
        Competitor.objects.create(
            analysis_run=self.run,
            name="Motorbae",
            url="https://motorbae.store",
            industry="Fashion accessories",
        )
        Competitor.objects.create(analysis_run=self.run, name="Wayward", url="https://wayward.store")
        vendor = BacklinkProvider.objects.create(slug="vendor-a", display_name="Vendor A")
        _product(vendor, "techblog.com", cents=400_000, da=70)
        _product(vendor, "stylemag.com", cents=200_000, da=60, niches=["Fashion"])
        _product(vendor, "carsdaily.com", cents=200_000, da=90, niches=["Automotive"])
        for i, text in enumerate(["Motorbae and Wayward are popular.", "Try Motorbae."]):
            track = PromptTrack.objects.create(analysis_run=self.run, prompt_text=f"best cases {i}")
            result = PromptResult.objects.create(prompt_track=track, engine="chatgpt", response_text=text)
            PromptCitation.objects.create(
                prompt_result=result, url="https://techblog.com/a", domain="techblog.com"
            )

    def test_a_gap_we_sell_carries_the_offer_and_the_competitors_ai_named(self):
        report = citation_gaps.report_for_run(self.run, verify=False)
        gap = next(t for t in report["targets"] if t["domain"] == "techblog.com")
        self.assertEqual(gap["offer"]["credits"], 10_000)
        self.assertEqual(gap["competitors_named"], ["Motorbae", "Wayward"])

    def test_similar_sites_follow_the_brands_industry_and_skip_exact_offers(self):
        rows, basis = marketplace.similar_offers(self.run, exclude={"techblog.com"})
        self.assertEqual(basis, "niche")
        self.assertEqual([r["domain"] for r in rows], ["stylemag.com"])

    def test_without_a_known_industry_similar_sites_fall_back_to_popular(self):
        Competitor.objects.filter(analysis_run=self.run).update(industry="")
        rows, basis = marketplace.similar_offers(self.run, exclude={"techblog.com"})
        self.assertEqual(basis, "popular")
        self.assertEqual(rows[0]["domain"], "carsdaily.com")
