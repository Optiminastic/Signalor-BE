"""An unpaid account sees a taste of its results: some visible, some masked, some refused."""

from unittest import mock

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from apps.accounts.models import Subscription
from apps.analyzer.models import AnalysisRun, Competitor
from apps.organizations.models import Organization

OWNER = "owner@brand.in"
ENFORCED = {"SUBSCRIPTION_REQUIRED": "true"}
SECRET_NAMES = [f"Secret Rival {n}" for n in range(6)]


class ResultGateCase(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://brand.in", email=OWNER, brand_name="Brand", organization=self.org, status="complete"
        )
        for n, name in enumerate(SECRET_NAMES):
            Competitor.objects.create(
                analysis_run=self.run, name=name, url=f"https://rival{n}.com", relevance_score=100 - n
            )
        self.client = APIClient()

    def get(self, route):
        return self.client.get(reverse(f"analyzer:{route}", kwargs={"slug": self.run.slug}))

    def enforced(self):
        return mock.patch.dict("os.environ", ENFORCED)


class BlurredSectionTests(ResultGateCase):
    def test_unpaid_account_sees_only_the_first_rows_for_real(self):
        with self.enforced():
            body = self.get("competitor-list-create").json()
        assert len(body) == len(SECRET_NAMES)
        assert [row["name"] for row in body[:3]] == SECRET_NAMES[:3]
        assert all(row["locked"] is True for row in body[3:])

    def test_masked_rows_carry_no_real_value(self):
        with self.enforced():
            text = self.get("competitor-list-create").content.decode()
        for name in SECRET_NAMES[3:]:
            assert name not in text
        assert "rival5.com" not in text

    def test_paid_account_sees_every_row(self):
        Subscription.objects.create(email=OWNER, plan="starter", status="active")
        with self.enforced():
            body = self.get("competitor-list-create").json()
        assert [row["name"] for row in body] == SECRET_NAMES

    def test_everything_is_real_when_payment_is_not_enforced(self):
        with mock.patch.dict("os.environ", {"SUBSCRIPTION_REQUIRED": "false"}):
            body = self.get("competitor-list-create").json()
        assert [row["name"] for row in body] == SECRET_NAMES

    def test_internal_email_sees_every_row(self):
        self.org.owner_email = "dev@optiminastic.com"
        self.org.save(update_fields=["owner_email"])
        with self.enforced():
            body = self.get("competitor-list-create").json()
        assert [row["name"] for row in body] == SECRET_NAMES


class LockedSectionTests(ResultGateCase):
    def test_unpaid_account_is_refused_with_a_machine_readable_code(self):
        with self.enforced():
            response = self.get("content-pages")
        assert response.status_code == 403
        body = response.json()
        assert body["code"] == "feature_locked"
        assert body["upgrade_required"] is True

    def test_every_method_is_refused_not_only_reads(self):
        with self.enforced():
            response = self.client.post(
                reverse("analyzer:backlink-profile", kwargs={"slug": self.run.slug}), {}, format="json"
            )
        assert response.status_code == 403

    def test_paid_account_gets_past_the_gate(self):
        Subscription.objects.create(email=OWNER, plan="starter", status="active")
        with self.enforced():
            response = self.get("content-pages")
        assert response.status_code != 403 or response.json().get("code") != "feature_locked"


class VisibleSectionTests(ResultGateCase):
    def test_overview_scores_are_never_gated(self):
        with self.enforced():
            response = self.get("overview-kpis")
        assert response.status_code == 200
        assert "locked" not in response.content.decode()

    def test_the_gate_follows_the_brands_owner_not_a_claimed_email(self):
        with self.enforced():
            response = self.client.get(
                reverse("analyzer:content-pages", kwargs={"slug": self.run.slug})
                + "?email=dev@optiminastic.com"
            )
        assert response.status_code == 403

    def test_an_unknown_slug_is_left_to_the_view(self):
        with self.enforced():
            response = self.client.get(reverse("analyzer:content-pages", kwargs={"slug": "no-such-run"}))
        assert response.status_code == 404


class CitedSitesPopupTests(ResultGateCase):
    """The first-visit popup gives an unpaid account a taste, unlike the other backlink pages."""

    def test_unpaid_account_gets_the_first_sites_and_the_real_count(self):
        names = [f"site{n}.com" for n in range(4)]
        group = {"count": 8, "sites": [{"domain": n, "prompts": 1, "engines": ["claude"]} for n in names]}
        body = {"first_analysis": True, "total": 8, "top": group["sites"], "on_request": group}
        with self.enforced(), mock.patch("apps.analyzer.services.cited_sites.summary", return_value=body):
            response = self.get("backlink-cited-sites")
        assert response.status_code == 200
        seen = response.json()["on_request"]
        assert seen["count"] == 8
        assert [s["domain"] for s in seen["sites"][:3]] == names[:3]
        assert "site3.com" not in response.content.decode()
