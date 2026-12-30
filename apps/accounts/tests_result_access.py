"""Which result sections an unpaid account sees, sees blurred, or cannot open."""

from datetime import timedelta
from unittest import mock

from django.test import SimpleTestCase, TestCase
from django.utils import timezone

from apps.accounts import result_access
from apps.accounts.models import Subscription

ENFORCED = {"SUBSCRIPTION_REQUIRED": "true"}


class SectionTableTests(SimpleTestCase):
    def test_every_state_is_one_of_the_three(self):
        assert set(result_access.SECTION_STATES.values()) <= {"visible", "blurred", "locked"}

    def test_the_split_is_about_twenty_forty_forty(self):
        states = list(result_access.SECTION_STATES.values())
        share = {s: states.count(s) / len(states) for s in ("visible", "blurred", "locked")}
        assert 0.1 <= share["visible"] <= 0.3
        assert 0.3 <= share["blurred"] <= 0.5
        assert 0.3 <= share["locked"] <= 0.5

    def test_a_route_without_a_section_is_visible(self):
        assert result_access.section_for_route("onboarding-start") is None


class MaskTests(SimpleTestCase):
    def test_keeps_the_first_rows_and_masks_the_rest(self):
        rows = [{"prompt": f"real {i}", "score": 40 + i} for i in range(5)]
        out = result_access.mask_payload({"items": rows}, keep=2)
        assert out["items"][:2] == rows[:2]
        for row in out["items"][2:]:
            assert row["locked"] is True
            assert "real" not in str(row)
            assert row["score"] == 0

    def test_no_real_value_survives_in_a_masked_row(self):
        rows = [{"domain": "secret.com", "n": 9, "tags": ["a", "b"], "meta": {"url": "https://x.io"}}] * 4
        masked = result_access.mask_payload(rows, keep=1)[1:]
        text = str(masked)
        assert "secret.com" not in text and "x.io" not in text and "'a'" not in text

    def test_leaves_scalars_and_short_lists_alone(self):
        data = {"score": 71, "items": [{"a": 1}], "label": "Good"}
        assert result_access.mask_payload(data, keep=3) == data

    def test_finds_lists_nested_in_the_payload(self):
        data = {"summary": {"top": [{"n": "a"}, {"n": "b"}, {"n": "c"}]}}
        out = result_access.mask_payload(data, keep=1)
        assert out["summary"]["top"][0] == {"n": "a"}
        assert out["summary"]["top"][2]["locked"] is True


class StateForTests(TestCase):
    def test_everything_is_visible_when_enforcement_is_off(self):
        with mock.patch.dict("os.environ", {"SUBSCRIPTION_REQUIRED": "false"}):
            assert result_access.state_for("a@b.com", "backlinks") == "visible"

    def test_internal_email_sees_everything(self):
        with mock.patch.dict("os.environ", ENFORCED):
            assert result_access.state_for("dev@optiminastic.com", "backlinks") == "visible"

    def test_unpaid_account_gets_the_table(self):
        with mock.patch.dict("os.environ", ENFORCED):
            assert result_access.state_for("new@b.com", "backlinks") == "locked"
            assert result_access.state_for("new@b.com", "competitors") == "blurred"
            assert result_access.state_for("new@b.com", "overview") == "visible"

    def test_active_subscription_sees_everything(self):
        Subscription.objects.create(email="paid@b.com", plan="starter", status="active")
        with mock.patch.dict("os.environ", ENFORCED):
            assert result_access.state_for("paid@b.com", "backlinks") == "visible"

    def test_an_ended_subscription_is_unpaid_again(self):
        Subscription.objects.create(
            email="old@b.com",
            plan="starter",
            status="trialing",
            free_grant_site="old.com",
            current_period_end=timezone.now() - timedelta(days=1),
        )
        with mock.patch.dict("os.environ", ENFORCED):
            assert result_access.state_for("old@b.com", "backlinks") == "locked"

    def test_access_map_covers_every_section(self):
        with mock.patch.dict("os.environ", ENFORCED):
            full = result_access.access_map("new@b.com")
        assert set(full) == set(result_access.SECTION_STATES)
        with mock.patch.dict("os.environ", ENFORCED):
            assert set(result_access.access_map("dev@optiminastic.com").values()) == {"visible"}


class StatusAccessMapTests(TestCase):
    """The subscription status carries the map the dashboard draws its blur and locks from."""

    def status(self, email):
        from apps.analyzer.tests.auth_helpers import signed_in

        with signed_in(email):
            return self.client.get("/api/payments/status/", {"email": email}).json()

    def test_unpaid_account_gets_the_table(self):
        with mock.patch.dict("os.environ", ENFORCED):
            body = self.status("new@b.com")
        assert body["access"] == result_access.SECTION_STATES

    def test_paid_account_gets_everything_visible(self):
        Subscription.objects.create(email="paid@b.com", plan="starter", status="active")
        with mock.patch.dict("os.environ", ENFORCED):
            body = self.status("paid@b.com")
        assert set(body["access"].values()) == {"visible"}

    def test_internal_email_gets_everything_visible(self):
        with mock.patch.dict("os.environ", ENFORCED):
            body = self.status("dev@optiminastic.com")
        assert set(body["access"].values()) == {"visible"}
