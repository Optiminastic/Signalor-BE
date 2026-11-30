"""Google Shopping checks: matching and prices (sandbox item shapes), the task
lifecycle with DataForSEO mocked (no network), spend guards and the API."""

import copy
import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from apps.analyzer.models import AnalysisRun
from apps.integrations.services.dataforseo import DataForSEOError
from apps.organizations.models import Organization
from apps.signals.management.commands import run_shopping_checks
from apps.signals.models import ProductAudit, ProductAuditPage, ShoppingCheck, ShoppingListing
from apps.signals.products.google import poll as poll_mod
from apps.signals.products.google import service
from apps.signals.products.google.match import (
    is_brand,
    price_mismatch,
    read_search,
    read_sellers,
    search_keyword,
)

FIXTURES = Path(__file__).parent / "fixtures"
CREDS = {"DATAFORSEO_LOGIN": "x", "DATAFORSEO_PASSWORD": "y", "SHOPPING_CHECKS_DAILY_BUDGET_USD": 5}
S = ShoppingListing.State


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"merchant_{name}.json").read_text(encoding="utf-8"))


def _with_items(name: str, items: list[dict]) -> dict:
    body = fixture(name)
    body["tasks"][0]["result"][0]["items"] = items
    return body


def serp(rank, domain, seller, price, currency="GBP", **extra):
    """A google_shopping_serp item built on the sandbox's exact shape."""
    base = next(
        i
        for i in fixture("products_get")["tasks"][0]["result"][0]["items"]
        if i["type"] == "google_shopping_serp"
    )
    return {
        **copy.deepcopy(base),
        "rank_group": rank,
        "domain": domain,
        "seller": seller,
        "price": price,
        "currency": currency,
        **extra,
    }


def shop(domain, name, total, currency="GBP", kind="shops_list"):
    base = next(i for i in fixture("sellers_get")["tasks"][0]["result"][0]["items"] if i["type"] == kind)
    return {
        **copy.deepcopy(base),
        "domain": domain,
        "seller_name": name,
        "total_price": total,
        "base_price": total,
        "currency": currency,
    }


def search_body(*items):
    return _with_items("products_get", list(items))


def sellers_body(*items):
    return _with_items("sellers_get", list(items))


class MatchTests(SimpleTestCase):
    def test_short_names_get_the_brand(self):
        self.assertEqual(search_keyword("Fell Pro", "Acme"), "Acme Fell Pro")
        self.assertEqual(search_keyword("Acme Fell", "Acme"), "Acme Fell")
        self.assertEqual(search_keyword("Fell Pro trail shoe", "Acme"), "Fell Pro trail shoe")

    def test_brand_by_domain_subdomain_or_seller_name(self):
        self.assertTrue(is_brand({"domain": "www.acme.co.uk"}, "acme.co.uk", "Acme"))
        self.assertTrue(is_brand({"domain": "shop.acme.co.uk"}, "acme.co.uk", "Acme"))
        self.assertTrue(is_brand({"domain": "", "seller": "ACME"}, "acme.co.uk", "Acme"))
        self.assertFalse(is_brand({"domain": "notacme.co.uk", "seller": "Acme Outlet"}, "acme.co.uk", "Acme"))
        self.assertFalse(is_brand({"seller": "AB"}, "", "AB"))  # names under 3 chars never match

    def test_best_ranked_own_listing_wins(self):
        body = search_body(
            serp(4, "rival.com", "Rival", 80),
            serp(7, "acme.co.uk", "Acme", 89.0),
            serp(2, "www.acme.co.uk", "Acme", 90.0),
        )
        res = read_search(body, domain="acme.co.uk", brand_name="Acme")
        self.assertEqual((res.found, res.rank, res.price, res.currency), (True, 2, Decimal("90.0"), "GBP"))
        self.assertEqual(set(res.product_ids), {"product_id", "data_docid", "gid"})

    def test_not_found_lists_competitors_and_ignores_ads(self):
        body = search_body(
            serp(1, "rival.com", "Rival", 80), {"type": "google_shopping_paid", "domain": "acme.co.uk"}
        )
        res = read_search(body, domain="acme.co.uk", brand_name="Acme")
        self.assertFalse(res.found)
        self.assertEqual([c["seller"] for c in res.competitors], ["Rival"])

    def test_price_mismatch_only_in_the_same_currency(self):
        self.assertTrue(price_mismatch(Decimal("95"), "GBP", "89.00", "GBP"))
        self.assertFalse(price_mismatch(Decimal("89.50"), "GBP", "89.00", "GBP"))  # under 1%
        self.assertFalse(price_mismatch(Decimal("95"), "USD", "89.00", "GBP"))
        self.assertFalse(price_mismatch(None, "GBP", "89.00", "GBP"))

    def test_sellers_cheapest_first_excluding_us_and_other_currencies(self):
        body = sellers_body(
            shop("acme.co.uk", "Acme", 89),
            shop("rival.com", "Rival", 84.5),
            shop("big.com", "Big", 99),
            shop("us.com", "US", 10, "USD"),
        )
        res = read_sellers(
            body, domain="acme.co.uk", brand_name="Acme", our_price=Decimal("90"), currency="GBP"
        )
        self.assertEqual([s["name"] for s in res.sellers], ["US", "Rival", "Big"])
        self.assertEqual((res.cheapest_other, res.is_cheapest), (Decimal("84.5"), False))


class _Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Acme", owner_email="o@acme.co.uk", url="https://www.acme.co.uk"
        )
        self.run = AnalysisRun.objects.create(
            url="https://acme.co.uk", organization=self.org, email="o@acme.co.uk", status="complete"
        )
        self.audit = ProductAudit.objects.create(organization=self.org, status="done", product_count=2)
        self.shoe = ProductAuditPage.objects.create(
            audit=self.audit,
            url="https://acme.co.uk/products/fell",
            name="Fell Pro trail shoe",
            score=90,
            price="89.00",
            currency="GBP",
        )
        self.cap = ProductAuditPage.objects.create(
            audit=self.audit,
            url="https://acme.co.uk/products/cap",
            name="Running cap",
            score=70,
            price="15.00",
            currency="GBP",
        )

    def fake_api(self, search, sellers, posts):
        """task_post: accept every task (cost 0.002 each); task_get: return the given bodies."""

        def post(path, payload, **kw):
            assert kw.get("max_retries") == 0 and kw.get("check_tasks") is False
            posts.append((path, payload))
            tasks = [
                {
                    "id": f"t-{path.split('/')[3]}-{p['tag']}",
                    "status_code": 20100,
                    "cost": 0.002,
                    "data": {"tag": p["tag"]},
                }
                for p in payload
            ]
            return {"status_code": 20000, "tasks": tasks}

        def get(path, **kw):
            return search(path) if "/products/" in path else sellers(path)

        return post, get

    def run_check(self, search, sellers=lambda p: sellers_body()):
        posts: list = []
        post, get = self.fake_api(search, sellers, posts)
        with (
            mock.patch.object(service, "post_live", side_effect=post),
            mock.patch.object(poll_mod, "post_live", side_effect=post),
            mock.patch.object(poll_mod, "get_task_result", side_effect=get),
        ):
            check = service.start_check(self.org)
            poll_mod.poll()  # searches ready -> sellers submitted
            poll_mod.poll()  # sellers ready -> done
        check.refresh_from_db()
        return check, posts


def in_queue():
    return {"status_code": 20000, "tasks": [{"status_code": 40602, "status_message": "Task In Queue."}]}


@override_settings(**CREDS)
class LifecycleTests(_Base):
    def test_found_product_gets_sellers_and_not_found_gets_competitors(self):
        def search(path):
            if path.endswith(str(ShoppingListing.objects.get(page=self.shoe).id)):
                return search_body(serp(3, "www.acme.co.uk", "Acme", 89.0), serp(1, "rival.com", "Rival", 85))
            return search_body(serp(1, "rival.com", "Rival", 12))

        check, posts = self.run_check(
            search, lambda p: sellers_body(shop("acme.co.uk", "Acme", 89), shop("rival.com", "Rival", 84))
        )
        self.assertEqual(
            (check.status, check.products_checked, check.found_count, check.undercut_count), ("done", 2, 1, 1)
        )
        self.assertEqual(check.cost_usd, Decimal("0.0060"))  # 2 searches + 1 sellers task
        shoe = ShoppingListing.objects.get(page=self.shoe)
        self.assertEqual(
            (shoe.state, shoe.rank, shoe.is_cheapest, shoe.price_mismatch), (S.DONE, 3, False, False)
        )
        cap = ShoppingListing.objects.get(page=self.cap)
        self.assertEqual((cap.found, cap.competitors[0]["seller"], cap.sellers_task_id), (False, "Rival", ""))
        self.assertEqual([p[0] for p in posts], [service.SEARCH_POST, service.SELLERS_POST])
        self.assertEqual(len(posts[0][1]), 2)  # one search task per product, one POST
        self.assertEqual(posts[0][1][0]["keyword"], "Fell Pro trail shoe")
        self.assertEqual(posts[0][1][1]["keyword"], "Acme Running cap")
        self.assertEqual(posts[0][1][0]["location_code"], 2826)  # .co.uk -> UK market

    def test_tasks_still_queued_wait_then_expire_without_resubmitting(self):
        check, posts = self.run_check(lambda p: in_queue())
        self.assertEqual(check.status, "running")
        self.assertEqual(ShoppingListing.objects.filter(state=S.SEARCHING).count(), 2)
        ShoppingListing.objects.update(created_at=timezone.now() - timedelta(hours=25))
        with mock.patch.object(poll_mod, "get_task_result", return_value=in_queue()):
            poll_mod.poll()
        check.refresh_from_db()
        self.assertEqual((check.status, check.error), ("failed", "No product could be checked."))
        self.assertEqual(len(posts), 1)

    def test_submit_failure_marks_listings_and_check_failed(self):
        with mock.patch.object(service, "post_live", side_effect=DataForSEOError("down")):
            check = service.start_check(self.org)
        check.refresh_from_db()
        self.assertEqual(check.status, "failed")
        self.assertEqual(set(ShoppingListing.objects.values_list("state", flat=True)), {S.FAILED})

    def test_a_second_poller_cannot_submit_sellers_twice(self):
        li = ShoppingListing.objects.create(
            shopping_check=ShoppingCheck.objects.create(organization=self.org),
            page=self.shoe,
            keyword="k",
            product_ids={"gid": "1"},
        )
        ShoppingListing.objects.filter(pk=li.pk).update(state=S.SUBMITTING_SELLERS)
        with mock.patch.object(poll_mod, "post_live") as post:
            poll_mod._submit_sellers(ShoppingListing.objects.get(pk=li.pk))
        post.assert_not_called()

    def test_interrupted_submit_finishes_without_sellers(self):
        check = ShoppingCheck.objects.create(organization=self.org)
        li = ShoppingListing.objects.create(
            shopping_check=check, page=self.shoe, keyword="k", state=S.SUBMITTING_SELLERS, found=True
        )
        ShoppingListing.objects.filter(pk=li.pk).update(updated_at=timezone.now() - timedelta(hours=2))
        poll_mod.poll()
        li.refresh_from_db()
        self.assertEqual((li.state, li.error), (S.DONE, "Other sellers unknown (interrupted)."))

    @override_settings(SHOPPING_CHECKS_DAILY_BUDGET_USD=0.004)
    def test_sellers_skipped_when_the_budget_is_reached(self):
        check, posts = self.run_check(lambda p: search_body(serp(1, "acme.co.uk", "Acme", 89.0)))
        self.assertEqual([p[0] for p in posts], [service.SEARCH_POST])
        self.assertIn("budget", ShoppingListing.objects.get(page=self.shoe).error)


class GuardTests(_Base):
    @override_settings(**CREDS)
    def test_no_audit_running_too_soon_budget(self):
        ProductAudit.objects.update(product_count=0)
        with self.assertRaises(service.CheckRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "no_audit")
        ProductAudit.objects.update(product_count=2)
        check = ShoppingCheck.objects.create(organization=self.org)
        with self.assertRaises(service.CheckRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "running")
        ShoppingCheck.objects.filter(pk=check.pk).update(status="done")
        with self.assertRaises(service.CheckRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "too_soon")
        ShoppingCheck.objects.filter(pk=check.pk).update(created_at=timezone.now() - timedelta(days=2))
        other = Organization.objects.create(name="O", owner_email="x@o.co", url="https://o.com")
        ShoppingCheck.objects.create(organization=other, status="done", cost_usd=Decimal("5"))
        with self.assertRaises(service.CheckRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "budget")

    @override_settings(DATAFORSEO_LOGIN="", DATAFORSEO_PASSWORD="")
    def test_not_configured(self):
        with self.assertRaises(service.CheckRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "not_configured")

    @override_settings(**CREDS, SHOPPING_CHECK_MAX_PRODUCTS=1)
    def test_product_cap_takes_the_best_scoring(self):
        with mock.patch.object(service, "_submit_searches"):
            check = service.start_check(self.org)
        self.assertEqual(list(check.listings.values_list("page__url", flat=True)), [self.shoe.url])

    @override_settings(**CREDS)
    def test_weekly_due_brands(self):
        self.assertEqual(list(run_shopping_checks.due_orgs()), [self.org])
        ShoppingCheck.objects.create(organization=self.org, status="done")
        self.assertEqual(list(run_shopping_checks.due_orgs()), [])


@override_settings(REQUIRE_VERIFIED_IDENTITY=False, **CREDS)
class ApiTests(_Base):
    def call(self, method, path, email="o@acme.co.uk"):
        with mock.patch("core.auth.identity.verified_email", return_value=email):
            return getattr(self.client, method)(f"/api/signals/runs/s/{self.run.slug}/{path}")

    def test_start_then_409_and_payload_joins_by_url(self):
        with mock.patch.object(service, "_submit_searches"):
            self.assertEqual(self.call("post", "products/google-shopping/").status_code, 202)
        res = self.call("post", "products/google-shopping/")
        self.assertEqual((res.status_code, res.json()["code"]), (409, "running"))
        block = self.call("get", "products/").json()["google_shopping"]
        self.assertEqual(block["check"]["status"], "running")
        self.assertEqual(block["check"]["listings"][self.shoe.url]["state"], "searching")

    def test_no_audit_is_400_and_out_of_scope_is_404(self):
        ProductAudit.objects.update(product_count=0)
        self.assertEqual(self.call("post", "products/google-shopping/").status_code, 400)
        self.assertEqual(self.call("post", "products/google-shopping/", email="x@evil.com").status_code, 404)
        self.assertEqual(
            self.call("get", "products/").json()["google_shopping"], {"configured": True, "check": None}
        )
