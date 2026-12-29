"""Backlinks > Profile tab: shaping, caching, the domain allow-list and access.

DataForSEO is never called here: the client functions are patched. What matters:

1. **Only the brand and its tracked competitors can be looked up.** A caller can
   never spend the brand's paid DataForSEO budget on an arbitrary site.
2. **Each answer is cached for a day** per domain and section, so switching between
   the brand and a competitor, or reopening the tab, costs nothing the second time.
3. **A verified stranger cannot read another brand's profile** (404, not 403).
"""

from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone

from apps.analyzer.models import AnalysisRun, BacklinkProfileCache, Competitor
from apps.analyzer.services import backlink_profile as bp
from apps.integrations.services.dataforseo import DataForSEOError, DataForSEONotConfigured
from apps.organizations.models import Organization

SUMMARY = {
    "referring_domains": 210,
    "backlinks": 7975,
    "rank": 71,
    "backlinks_spam_score": 9,
    "referring_pages": 7542,
    "broken_backlinks": 14,
    "broken_pages": 6,
    "info": {"target_spam_score": 7},
}
HISTORY = [
    {
        "date": "2026-11-01 00:00:00 +00:00",
        "referring_domains": 200,
        "backlinks": 7000,
        "rank": 70,
        "new_backlinks": 40,
        "lost_backlinks": 5,
        "new_referring_domains": 4,
        "lost_referring_domains": 1,
    },
    {
        "date": "2026-10-01 00:00:00 +00:00",
        "referring_domains": 190,
        "backlinks": 6800,
        "rank": 69,
        "new_backlinks": 30,
        "lost_backlinks": 8,
        "new_referring_domains": 3,
        "lost_referring_domains": 2,
    },
]
DOMAIN_ROW = {
    "domain": "blog.example",
    "backlinks": 12,
    "referring_pages": 9,
    "rank": 61,
    "backlinks_spam_score": 2,
    "first_seen": "2026-10-05 10:00:00 +00:00",
    "broken_backlinks": 1,
}

DFS = "apps.integrations.services.dataforseo"


class _Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", owner_email="o@acme.com")
        self.run = AnalysisRun.objects.create(
            url="https://www.acme.com/", organization=self.org, brand_name="Acme"
        )
        Competitor.objects.create(analysis_run=self.run, name="Rival", url="https://rival.io/pricing")

    def _as(self, email):
        """Simulate a verified JWT principal (never a client-supplied claim)."""
        from core.auth.jwt import VerifiedUser

        return patch(
            "rest_framework.request.Request.user",
            new_callable=lambda: property(lambda _self: VerifiedUser(email=email)),
        )

    def _get(self, path, **params):
        return self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/backlinks/{path}", params)


class ShapingTests(_Base):
    def test_summary_maps_dataforseo_fields(self):
        self.assertEqual(
            bp.shape_summary(SUMMARY),
            {
                "referring_domains": 210,
                "backlinks": 7975,
                "authority": 71,
                "link_spam_score": 9,
                "linking_pages": 7542,
                "broken_links": 14,
                "broken_pages": 6,
                "site_spam_score": 7,
                "referring_ips": 0,
                "link_types": {"anchor": 0, "image": 0},
                "link_attributes": {"nofollow": 0, "sponsored": 0, "ugc": 0},
            },
        )

    def test_history_is_monthly_and_oldest_first(self):
        rows = bp.shape_history(HISTORY)
        self.assertEqual([r["month"] for r in rows], ["2026-10", "2026-11"])
        self.assertEqual(rows[1]["new_domains"], 4)
        self.assertEqual(rows[1]["lost_backlinks"], 5)

    def test_history_keeps_only_the_last_twelve_months(self):
        items = [{"date": f"20{25 + m // 12}-{m % 12 + 1:02d}-01", "backlinks": m} for m in range(20)]
        self.assertEqual(len(bp.shape_history(items)), 12)

    def test_referring_domain_row(self):
        row = bp.shape_table_row("domains", DOMAIN_ROW)
        self.assertEqual(row["authority"], 61)
        self.assertEqual(row["linking_pages"], 9)
        self.assertEqual(row["first_seen"], "2026-10-05")

    def test_missing_numbers_read_as_zero(self):
        self.assertEqual(bp.shape_summary({})["backlinks"], 0)


class DomainTests(_Base):
    def test_brand_first_then_competitors_as_bare_domains(self):
        self.assertEqual(
            [(d["domain"], d["is_brand"]) for d in bp.profile_domains(self.run)],
            [("acme.com", True), ("rival.io", False)],
        )


class CacheTests(_Base):
    def test_second_look_does_not_call_dataforseo(self):
        with (
            patch(f"{DFS}.fetch_backlink_summary", return_value=SUMMARY) as summary,
            patch(f"{DFS}.fetch_backlink_history", return_value=HISTORY) as history,
        ):
            bp.get_overview("acme.com")
            bp.get_overview("acme.com")
        self.assertEqual(summary.call_count, 1)
        self.assertEqual(history.call_count, 1)

    def test_a_month_old_answer_is_fetched_again(self):
        BacklinkProfileCache.objects.create(
            domain="acme.com",
            section="table:domains",
            payload={"rows": [{"domain": "old.example"}], "total": 1},
            fetched_at=timezone.now() - timedelta(days=31),
        )
        with patch(f"{DFS}.fetch_backlink_table", return_value=([DOMAIN_ROW], 1)) as table:
            out = bp.get_table("acme.com", "domains")
        table.assert_called_once()
        self.assertEqual(out["total"], 1)
        self.assertEqual(out["rows"][0]["domain"], "blog.example")


class EmptyCacheTests(_Base):
    def _row(self, payload, hours):
        BacklinkProfileCache.objects.create(
            domain="acme.com",
            section="gap:x",
            payload=payload,
            fetched_at=timezone.now() - timedelta(hours=hours),
        )

    def test_an_empty_answer_is_asked_again_after_a_day(self):
        self._row([], 25)
        payload, _ = bp._cached("acme.com", "gap:x", lambda: [{"domain": "blog.example"}])
        self.assertEqual(payload, [{"domain": "blog.example"}])

    def test_what_counts_as_empty(self):
        for payload in ([], {}, {"items": [], "total": 0}, {"rows": []}, {"referring_domains": 0}):
            self.assertTrue(bp._is_empty(payload), payload)
        for payload in ([1], {"items": [1]}, {"referring_domains": 4}, {"81-100": 0, "61-80": 2}):
            self.assertFalse(bp._is_empty(payload), payload)

    def test_an_old_copy_is_shown_when_dataforseo_cannot_answer(self):
        def out_of_credit():
            raise DataForSEOError("402")

        with self.assertRaises(DataForSEOError):  # nothing saved to show
            bp._cached("acme.com", "gap:x", out_of_credit)
        self._row([{"domain": "old.example"}], 24 * 90)
        payload, saved_at = bp._cached("acme.com", "gap:x", out_of_credit)
        self.assertEqual(payload, [{"domain": "old.example"}])
        # Still dated when it was fetched, so it is tried again next time.
        self.assertLess(saved_at, (timezone.now() - timedelta(days=89)).isoformat())

    def test_a_full_answer_is_kept_for_a_month(self):
        self._row([{"domain": "old.example"}], 24 * 29)
        payload, _ = bp._cached("acme.com", "gap:x", lambda: self.fail("should use the cache"))
        self.assertEqual(payload, [{"domain": "old.example"}])

    def test_the_link_gap_asks_for_sites_linking_to_any_competitor(self):
        from apps.integrations.services import dataforseo

        with (
            patch.object(dataforseo, "_post", return_value={"tasks": [{"result": [{"items": []}]}]}) as post,
            patch.object(dataforseo, "_normalize_target", side_effect=lambda t: t),
        ):
            try:
                dataforseo.fetch_domain_intersection(["a.com", "b.com"], ["acme.com"])
            except Exception:  # noqa: BLE001 - only the request matters here
                pass
        task = post.call_args.args[1][0]
        self.assertEqual(task["intersection_mode"], "partial")
        self.assertEqual(task["exclude_targets"], ["acme.com"])


class ViewTests(_Base):
    def test_owner_gets_the_brand_profile_by_default(self):
        with (
            self._as("o@acme.com"),
            patch(f"{DFS}.fetch_backlink_summary", return_value=SUMMARY),
            patch(f"{DFS}.fetch_backlink_history", return_value=HISTORY),
        ):
            resp = self._get("profile/")
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["domain"], "acme.com")
        self.assertEqual(body["summary"]["referring_domains"], 210)
        self.assertEqual(len(body["domains"]), 2)

    def test_a_competitor_can_be_looked_up(self):
        with (
            self._as("o@acme.com"),
            patch(f"{DFS}.fetch_backlink_table", return_value=([DOMAIN_ROW], 1)) as t,
        ):
            resp = self._get("profile/table/", domain="https://www.rival.io", tab="domains")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(t.call_args.args[0], "rival.io")

    def test_an_arbitrary_domain_is_refused_without_a_paid_call(self):
        with self._as("o@acme.com"), patch(f"{DFS}.fetch_backlink_summary") as summary:
            resp = self._get("profile/", domain="someone-else.com")
        self.assertEqual(resp.status_code, 404)
        summary.assert_not_called()

    def test_unknown_table_is_a_400(self):
        with self._as("o@acme.com"):
            self.assertEqual(self._get("profile/table/", tab="secrets").status_code, 400)

    def test_a_verified_stranger_gets_404(self):
        with self._as("stranger@example.com"), patch(f"{DFS}.fetch_backlink_summary") as summary:
            resp = self._get("profile/")
        self.assertEqual(resp.status_code, 404)
        summary.assert_not_called()

    def test_dataforseo_not_configured_is_a_503_with_a_code(self):
        with (
            self._as("o@acme.com"),
            patch(f"{DFS}.fetch_backlink_summary", side_effect=DataForSEONotConfigured("no creds")),
        ):
            resp = self._get("profile/")
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["code"], "not_configured")

    def test_dataforseo_failure_is_a_502_without_internals(self):
        with (
            self._as("o@acme.com"),
            patch(f"{DFS}.fetch_backlink_summary", side_effect=DataForSEOError("40204 secret detail")),
        ):
            resp = self._get("profile/")
        self.assertEqual(resp.status_code, 502)
        self.assertNotIn("secret", resp.content.decode())
