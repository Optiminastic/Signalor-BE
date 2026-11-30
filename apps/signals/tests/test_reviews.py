"""Shopping > Reviews: parsing (sandbox item shapes), stats, the refresh lifecycle with
DataForSEO mocked (no network), spend guards and the API."""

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
from apps.signals.models import (
    ProductAudit,
    ProductAuditPage,
    Review,
    ReviewRefresh,
    ReviewSnapshot,
    ReviewSource,
    ShoppingCheck,
    ShoppingListing,
)
from apps.signals.reviews import service, stats
from apps.signals.reviews.parse import match_listing, read_google, read_trustpilot

FIXTURES = Path(__file__).parent / "fixtures"
CREDS = {"DATAFORSEO_LOGIN": "x", "DATAFORSEO_PASSWORD": "y", "REVIEWS_DAILY_BUDGET_USD": 2}
NOW = timezone.now()


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / f"reviews_{name}.json").read_text(encoding="utf-8"))


def _item(name: str) -> dict:
    return copy.deepcopy(fixture(name)["tasks"][0]["result"][0]["items"][0])


def with_items(name: str, items: list[dict], **result) -> dict:
    body = fixture(name)
    body["tasks"][0]["result"][0].update(items=items, **result)
    return body


def g_review(stars, text="Great shoes", answer="", days_ago=1, highlight=None):
    item = _item("google_get")
    item.update(
        rating={**item["rating"], "value": stars},
        review_text=text,
        owner_answer=answer,
        timestamp=(NOW - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S +00:00"),
        review_highlights=[highlight] if highlight else [],
    )
    return item


def tp_review(stars, responses=(), days_ago=1):
    item = _item("trustpilot_get")
    item.update(
        rating={**item["rating"], "value": stars},
        title="Ok",
        review_text="Fine",
        responses=[{"title": "", "text": r, "timestamp": ""} for r in responses],
        timestamp=(NOW - timedelta(days=days_ago)).strftime("%Y-%m-%d %H:%M:%S +00:00"),
    )
    return item


def info(domain, cid="123"):
    item = _item("business_info")
    item.update(domain=domain, url=f"https://{domain}/", cid=cid, title="Acme Running")
    return with_items("business_info", [item])


class ParseTests(SimpleTestCase):
    def test_google_listing_only_when_its_website_is_the_brand(self):
        self.assertEqual(match_listing(info("www.acme.co.uk"), "acme.co.uk").cid, "123")
        self.assertEqual(match_listing(info("shop.acme.co.uk"), "acme.co.uk").name, "Acme Running")
        self.assertIsNone(match_listing(info("acme-plumbing.com"), "acme.co.uk"))
        self.assertIsNone(match_listing(info("acme.co.uk"), ""))

    def test_google_reviews_ratings_replies_and_highlights(self):
        body = with_items(
            "google_get",
            [
                g_review(5, highlight={"feature": "Fit", "assessment": "good"}),
                g_review(1, answer="Sorry!"),
                g_review(2, highlight={"feature": "Fit", "assessment": "good"}),
            ],
            rating={"rating_type": "Max5", "value": 4.4, "votes_count": 210, "rating_max": 5},
            reviews_count=210,
        )
        got = read_google(body)
        self.assertEqual((got.rating, got.total_reviews, len(got.reviews)), (4.4, 210, 3))
        self.assertEqual([r["replied"] for r in got.reviews], [False, True, False])
        self.assertEqual(got.highlights, [{"feature": "Fit", "assessment": "good", "count": 2}])
        self.assertIsNotNone(got.reviews[0]["posted_at"])

    def test_trustpilot_responses_count_as_replies_and_null_rating_stays_null(self):
        got = read_trustpilot(
            with_items("trustpilot_get", [tp_review(4, responses=["Thanks"]), tp_review(1)])
        )
        self.assertEqual([r["replied"] for r in got.reviews], [True, False])
        self.assertIsNone(got.rating)  # sandbox business rating is null: never shown as 0

    def test_text_is_plain(self):
        got = read_google(with_items("google_get", [g_review(5, text="**Love** [them](https://x.y)")]))
        self.assertEqual(got.reviews[0]["text"], "Love them")


class StatsTests(SimpleTestCase):
    def test_breakdown_reply_rate_recent_and_needs_reply(self):
        rows = [
            {"rating": 5, "replied": True, "posted_at": NOW - timedelta(days=5)},
            {"rating": 1, "replied": False, "posted_at": NOW - timedelta(days=200)},
            {"rating": 2, "replied": False, "posted_at": NOW - timedelta(days=10)},
        ]
        self.assertEqual(stats.breakdown(rows), {"1": 1, "2": 1, "3": 0, "4": 0, "5": 1})
        self.assertEqual(stats.reply_rate(rows), 33.3)
        self.assertEqual(stats.recent_average(rows, NOW), 3.5)  # the 200-day-old review is left out
        self.assertTrue(stats.needs_reply(2, False))
        self.assertFalse(stats.needs_reply(2, True))
        self.assertFalse(stats.needs_reply(3, False))
        self.assertIsNone(stats.reply_rate([]))


class _Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Acme Running", owner_email="o@acme.co.uk", url="https://www.acme.co.uk"
        )
        self.run = AnalysisRun.objects.create(
            url="https://acme.co.uk", organization=self.org, email="o@acme.co.uk", status="complete"
        )

    def refresh_with(self, *, info_body, google_body, trustpilot_body, posts=None):
        posts = posts if posts is not None else []

        def post(path, payload, **kw):
            posts.append(path)
            if path == service.INFO_LIVE:
                return {**info_body, "tasks": [{**info_body["tasks"][0], "cost": 0.01}]}
            return {
                "status_code": 20000,
                "tasks": [{"id": f"t-{payload[0]['tag']}", "status_code": 20100, "cost": 0.004}],
            }

        def get(path, **kw):
            return google_body if "/google/" in path else trustpilot_body

        with (
            mock.patch.object(service, "post_live", side_effect=post),
            mock.patch.object(service, "get_task_result", side_effect=get),
        ):
            refresh = service.start_refresh(self.org, background=False)
            service.poll()
        refresh.refresh_from_db()
        return refresh, posts


@override_settings(**CREDS)
class LifecycleTests(_Base):
    def test_full_refresh_stores_both_sources(self):
        refresh, posts = self.refresh_with(
            info_body=info("acme.co.uk"),
            google_body=with_items(
                "google_get",
                [g_review(5), g_review(1)],
                rating={"value": 4.6, "votes_count": 88},
                reviews_count=88,
            ),
            trustpilot_body=with_items(
                "trustpilot_get", [tp_review(4)], rating={"value": 4.1}, reviews_count=12
            ),
        )
        self.assertEqual((refresh.status, refresh.cost_usd, refresh.notes), ("done", Decimal("0.0180"), []))
        google = ReviewSnapshot.objects.get(source__kind="google")
        self.assertEqual(
            (google.rating, google.total_reviews, google.fetched, google.reply_rate), (4.6, 88, 2, 0.0)
        )
        self.assertEqual(ReviewSource.objects.get(kind="trustpilot").external_id, "acme.co.uk")
        self.assertEqual(posts.count(service.INFO_LIVE), 1)

    def test_listing_lookup_happens_once(self):
        ReviewSource.objects.create(organization=self.org, kind="google", external_id="999", name="Acme")
        _, posts = self.refresh_with(
            info_body=info("acme.co.uk"),
            google_body=with_items("google_get", []),
            trustpilot_body=with_items("trustpilot_get", []),
        )
        self.assertNotIn(service.INFO_LIVE, posts)

    def test_no_matching_google_listing_is_noted_and_trustpilot_still_runs(self):
        refresh, _ = self.refresh_with(
            info_body=info("someone-else.com"),
            google_body={},
            trustpilot_body=with_items("trustpilot_get", [tp_review(5)]),
        )
        self.assertEqual((refresh.status, refresh.notes), ("done", [service.NO_GOOGLE]))
        self.assertFalse(ReviewSource.objects.filter(kind="google").exists())

    def test_no_trustpilot_page_is_empty_not_zero_stars(self):
        empty = {
            "status_code": 20000,
            "tasks": [{"status_code": 40102, "status_message": "No Search Results."}],
        }
        self.refresh_with(info_body=info("other.com"), google_body={}, trustpilot_body=empty)
        snap = ReviewSnapshot.objects.get(source__kind="trustpilot")
        self.assertEqual((snap.status, snap.rating, snap.fetched), ("done", None, 0))

    def test_queued_waits_then_expires(self):
        queued = {"status_code": 20000, "tasks": [{"status_code": 40602}]}
        refresh, _ = self.refresh_with(
            info_body=info("other.com"), google_body=queued, trustpilot_body=queued
        )
        self.assertEqual(refresh.status, "running")
        ReviewSnapshot.objects.update(created_at=timezone.now() - timedelta(hours=25))
        with mock.patch.object(service, "get_task_result", return_value=queued):
            service.poll()
        refresh.refresh_from_db()
        self.assertEqual(refresh.status, "failed")

    def test_unsubmitted_snapshot_is_released(self):
        refresh = ReviewRefresh.objects.create(organization=self.org)
        src = ReviewSource.objects.create(organization=self.org, kind="trustpilot", external_id="acme.co.uk")
        snap = ReviewSnapshot.objects.create(refresh=refresh, source=src)
        ReviewSnapshot.objects.filter(pk=snap.pk).update(created_at=timezone.now() - timedelta(hours=2))
        service.poll()
        refresh.refresh_from_db()
        self.assertEqual(refresh.status, "failed")

    def test_lookup_failure_still_runs_trustpilot(self):
        def post(path, payload, **kw):
            if path == service.INFO_LIVE:
                raise DataForSEOError("down")
            return {"status_code": 20000, "tasks": [{"id": "t", "status_code": 20100, "cost": 0.001}]}

        with mock.patch.object(service, "post_live", side_effect=post):
            refresh = service.start_refresh(self.org, background=False)
        self.assertEqual(list(ReviewSnapshot.objects.values_list("source__kind", flat=True)), ["trustpilot"])
        refresh.refresh_from_db()
        # An error is never reported as "not found" (out of credit gave a false "not found").
        self.assertEqual(refresh.notes, [service.GOOGLE_LOOKUP_FAILED])

    def test_lookup_with_no_results_is_not_found(self):
        empty = {
            "status_code": 20000,
            "tasks": [{"status_code": 40102, "status_message": "No Search Results.", "cost": 0.01}],
        }
        refresh, _ = self.refresh_with(
            info_body=empty, google_body={}, trustpilot_body=with_items("trustpilot_get", [])
        )
        self.assertEqual(refresh.notes, [service.NO_GOOGLE])

    def test_lookup_refused_by_the_api_is_a_failed_lookup(self):
        refused = {
            "status_code": 20000,
            "tasks": [{"status_code": 40200, "status_message": "Payment Required.", "cost": 0}],
        }
        refresh, _ = self.refresh_with(
            info_body=refused, google_body={}, trustpilot_body=with_items("trustpilot_get", [])
        )
        self.assertEqual(refresh.notes, [service.GOOGLE_LOOKUP_FAILED])

    @override_settings(REVIEWS_DAILY_BUDGET_USD=0.012)
    def test_budget_skips_the_rest(self):
        self.refresh_with(
            info_body=info("acme.co.uk"),
            google_body=with_items("google_get", []),
            trustpilot_body=with_items("trustpilot_get", []),
        )
        self.assertIn("budget", ReviewSnapshot.objects.get(source__kind="trustpilot").error)


class GuardTests(_Base):
    @override_settings(**CREDS)
    def test_running_too_soon_budget(self):
        refresh = ReviewRefresh.objects.create(organization=self.org)
        with self.assertRaises(service.RefreshRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "running")
        ReviewRefresh.objects.filter(pk=refresh.pk).update(status="done")
        with self.assertRaises(service.RefreshRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "too_soon")
        ReviewRefresh.objects.filter(pk=refresh.pk).update(created_at=timezone.now() - timedelta(days=2))
        other = Organization.objects.create(name="O", owner_email="x@o.co", url="https://o.com")
        ReviewRefresh.objects.create(organization=other, status="done", cost_usd=Decimal("2"))
        with self.assertRaises(service.RefreshRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "budget")

    @override_settings(DATAFORSEO_LOGIN="", DATAFORSEO_PASSWORD="")
    def test_not_configured(self):
        with self.assertRaises(service.RefreshRefused) as ctx:
            service.check_can_start(self.org)
        self.assertEqual(ctx.exception.code, "not_configured")

    @override_settings(**CREDS)
    def test_weekly_due_brands(self):
        self.assertEqual(list(run_shopping_checks.due_review_orgs()), [self.org])
        ReviewRefresh.objects.create(organization=self.org, status="done")
        self.assertEqual(list(run_shopping_checks.due_review_orgs()), [])


@override_settings(REQUIRE_VERIFIED_IDENTITY=False, **CREDS)
class ApiTests(_Base):
    def call(self, method, path, email="o@acme.co.uk"):
        with mock.patch("core.auth.identity.verified_email", return_value=email):
            return getattr(self.client, method)(f"/api/signals/runs/s/{self.run.slug}/{path}")

    def test_payload_with_needs_reply_trend_and_product_ratings(self):
        self.refresh_with(
            info_body=info("acme.co.uk"),
            google_body=with_items(
                "google_get",
                [g_review(1, days_ago=2), g_review(5, days_ago=1), g_review(2, answer="Sorry", days_ago=3)],
                rating={"value": 4.2, "votes_count": 40},
            ),
            trustpilot_body=with_items("trustpilot_get", [tp_review(2)]),
        )
        audit = ProductAudit.objects.create(organization=self.org, status="done", product_count=1)
        page = ProductAuditPage.objects.create(audit=audit, url="https://acme.co.uk/p/a", name="Fell Pro")
        check = ShoppingCheck.objects.create(organization=self.org, status="done")
        ShoppingListing.objects.create(
            shopping_check=check, page=page, keyword="k", found=True, rating=4.3, reviews_count=19
        )
        body = self.call("get", "reviews/").json()
        self.assertEqual([s["kind"] for s in body["sources"]], ["google", "trustpilot"])
        self.assertEqual(
            [r["rating"] for r in body["needs_reply"]], [2, 1]
        )  # newest first, answered one excluded
        self.assertEqual(len(body["recent"]), 4)
        self.assertEqual(
            body["product_ratings"],
            [{"url": page.url, "name": "Fell Pro", "rating": 4.3, "reviews_count": 19}],
        )
        self.assertEqual(len(body["sources"][0]["trend"]), 1)

    def test_refresh_is_202_then_409_and_out_of_scope_is_404(self):
        with mock.patch.object(service, "run_in_background_with_status"):
            self.assertEqual(self.call("post", "reviews/refresh/").status_code, 202)
        self.assertEqual(self.call("post", "reviews/refresh/").json()["code"], "running")
        self.assertEqual(self.call("get", "reviews/", email="x@evil.com").status_code, 404)
        self.assertEqual(self.call("post", "reviews/refresh/", email="x@evil.com").status_code, 404)
        self.assertEqual(Review.objects.count(), 0)
