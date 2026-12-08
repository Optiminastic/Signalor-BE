"""Phase 5: exports, drip, staff notes, Slack, funnel estimates, retry, release, payouts."""

import csv
import io
from datetime import timedelta
from decimal import Decimal
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Subscription, User
from apps.admin_console.models import AdminAlert, AdminAuditLog, AuditRecordImmutableError, StaffNote
from apps.admin_console.services import alerts
from apps.admin_console.services.alerts import Finding
from apps.admin_console.services.exports import _cell
from apps.admin_console.services.tokens import issue_token
from apps.analyzer.models import AnalysisRun
from apps.drip.models import DripSendLog, PricingDripState
from apps.growth_agent.models import GrowthProgram
from apps.organizations.models import Organization
from apps.partners.models import Partner, PartnerCommission, PartnerPayout

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "phase5"}}


class _Base(TestCase):
    def setUp(self):
        cache.clear()
        self.staff = User.objects.create_user(
            username="staff", email="staff@optiminastic.com", password="x" * 12, is_staff=True
        )
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(self.staff)}")
        self.org = Organization.objects.create(
            name="Acme", url="https://acme.com", slug="acme", owner_email="o@acme.com"
        )


@override_settings(CACHES=LOCMEM)
class ExportTests(_Base):
    def test_users_csv_audited_and_formula_safe(self):
        Subscription.objects.create(email="=cmd@acme.com", plan="starter", status="active")
        res = self.client.get(reverse("admin_console:export", kwargs={"dataset": "users"}))
        self.assertEqual(res.status_code, 200)
        self.assertIn("attachment;", res["Content-Disposition"])
        rows = list(csv.reader(io.StringIO(res.content.decode())))
        self.assertEqual(rows[0][0], "email")
        self.assertIn("'=cmd@acme.com", [r[0] for r in rows[1:]])
        log = AdminAuditLog.objects.get(action="exported")
        self.assertEqual(log.target, "users")

    def test_every_dataset_and_unknown(self):
        for name in ("users", "brands", "payments", "costs", "blocks"):
            res = self.client.get(reverse("admin_console:export", kwargs={"dataset": name}))
            self.assertEqual(res.status_code, 200, name)
        self.assertEqual(
            self.client.get(reverse("admin_console:export", kwargs={"dataset": "secrets"})).status_code, 404
        )

    def test_partner_payout_details_never_exported(self):
        Partner.objects.create(email="p@x.com", code="PX1", payout_details="IBAN GB00 SECRET")
        for name in ("users", "brands", "payments", "costs", "blocks"):
            body = self.client.get(reverse("admin_console:export", kwargs={"dataset": name})).content.decode()
            self.assertNotIn("SECRET", body)

    def test_cell_escaping(self):
        self.assertEqual(_cell("+1 evil"), "'+1 evil")
        self.assertEqual(_cell("-3.5"), "-3.5")  # a real number stays a number
        self.assertEqual(_cell(None), "")


class DripTests(_Base):
    def test_overview_and_user_detail(self):
        state = PricingDripState.objects.create(email="d@acme.com", current_step=2, failure_count=1)
        DripSendLog.objects.create(state=state, step=1, subject_variant="A", subject="Hi", success=True)
        DripSendLog.objects.create(
            state=state, step=2, subject_variant="A", subject="Hi", success=False, error="bounce"
        )
        data = self.client.get(reverse("admin_console:drip")).json()
        self.assertEqual(data["people"]["in_sequence"], 1)
        self.assertEqual(data["steps"][0]["sent"], 1)
        self.assertEqual(data["steps"][1]["failed"], 1)
        self.assertEqual(data["recent_failures"][0]["error"], "bounce")
        Subscription.objects.create(email="d@acme.com", plan="starter", status="active")
        detail = self.client.get(reverse("admin_console:user", kwargs={"email": "d@acme.com"})).json()
        self.assertEqual(len(detail["drip"]["sends"]), 2)


class NoteTests(_Base):
    def url(self, email="o@acme.com"):
        return reverse("admin_console:user-notes", kwargs={"email": email})

    def test_add_edit_keeps_history_and_audits(self):
        res = self.client.post(self.url(), {"body": "Asked about agency plan"}, format="json")
        self.assertEqual(res.status_code, 201)
        first = res.json()["results"][0]["id"]
        res = self.client.post(
            self.url(), {"body": "Asked about agency plan; call booked", "replaces": first}, format="json"
        )
        notes = res.json()["results"]
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0]["edited"])
        self.assertEqual(notes[0]["earlier_versions"][0]["body"], "Asked about agency plan")
        self.assertEqual(StaffNote.objects.count(), 2)
        self.assertEqual(AdminAuditLog.objects.filter(action="note_added").count(), 2)
        # Editing the replaced version again is refused.
        self.assertEqual(
            self.client.post(self.url(), {"body": "x", "replaces": first}, format="json").status_code, 400
        )

    def test_notes_are_append_only_and_scoped(self):
        self.client.post(self.url(), {"body": "hello"}, format="json")
        note = StaffNote.objects.get()
        with self.assertRaises(AuditRecordImmutableError):
            note.delete()
        with self.assertRaises(AuditRecordImmutableError):
            StaffNote.objects.all().update(body="x")
        # A note id from another account cannot be "edited" through this one.
        self.assertEqual(
            self.client.post(
                self.url("other@acme.com"), {"body": "y", "replaces": note.id}, format="json"
            ).status_code,
            404,
        )
        self.assertEqual(self.client.post(self.url(), {"body": "  "}, format="json").status_code, 400)


@override_settings(
    CACHES=LOCMEM, ADMIN_CONSOLE_ALERT_EMAILS=[], ADMIN_CONSOLE_SLACK_WEBHOOK_URL="https://hooks.slack.test/x"
)
class SlackTests(_Base):
    def test_posts_new_alerts_and_never_raises(self):
        post = mock.Mock()
        post.return_value.raise_for_status.return_value = None
        with mock.patch("requests.post", post):
            alerts.evaluate([Finding("k", "t", "critical", "Down", "detail")])
        self.assertEqual(post.call_count, 1)
        self.assertIn("Down", post.call_args.kwargs["json"]["text"])
        self.assertIsNotNone(AdminAlert.objects.get(key="k").notified_at)
        with mock.patch("requests.post", side_effect=RuntimeError("slack down")):
            alerts.evaluate([Finding("k2", "t", "warning", "Low")])  # must not raise
        self.assertIsNone(AdminAlert.objects.get(key="k2").notified_at)


class FunnelEstimateTests(_Base):
    def test_estimated_timings_reported_separately(self):
        user = User.objects.create_user(username="u1", email="o@acme.com", password="x" * 12)
        User.objects.filter(pk=user.pk).update(date_joined=timezone.now() - timedelta(hours=10))
        Organization.objects.filter(pk=self.org.pk).update(created_at=timezone.now() - timedelta(hours=4))
        data = self.client.get(reverse("admin_console:funnel")).json()
        self.assertEqual(data["timing_sample"]["recorded"], 0)
        self.assertEqual(data["timing_sample"]["estimated"], 1)
        self.assertAlmostEqual(data["median_hours_estimated"]["to_brand"], 6.0, delta=0.2)
        self.assertIsNone(data["median_hours"]["to_brand"])


class RetryTests(_Base):
    def _run(self, status="crawling", hours=3):
        run = AnalysisRun.objects.create(
            organization=self.org, url="https://acme.com", email="o@acme.com", status=status
        )
        AnalysisRun.objects.filter(pk=run.pk).update(updated_at=timezone.now() - timedelta(hours=hours))
        run.refresh_from_db()
        return run

    def url(self, slug):
        return reverse("admin_console:run-retry", kwargs={"slug": slug})

    @mock.patch("apps.analyzer.tasks.start_analysis_task")
    def test_closes_stuck_run_and_starts_fresh_one(self, start):
        run = self._run()
        with self.captureOnCommitCallbacks(execute=True):
            res = self.client.post(self.url(run.slug), {"reason": "worker died"}, format="json")
        self.assertEqual(res.status_code, 200, res.content)
        run.refresh_from_db()
        self.assertEqual(run.status, "failed")
        fresh = AnalysisRun.objects.get(slug=res.json()["new_run"])
        self.assertEqual((fresh.status, fresh.url, fresh.organization_id), ("pending", run.url, self.org.id))
        start.assert_called_once_with(fresh.id)
        self.assertEqual(AdminAuditLog.objects.get(action="run_retried").detail["new_run"], fresh.slug)

    @mock.patch("apps.analyzer.tasks.start_analysis_task")
    def test_refuses_recent_runs_and_over_budget(self, start):
        fresh = self._run(hours=1)
        self.assertEqual(
            self.client.post(self.url(fresh.slug), {"reason": "stuck?"}, format="json").status_code, 400
        )
        old = self._run()
        budget = mock.Mock(allowed=False, spent_usd=30.0, limit_usd=25.0)
        with mock.patch("apps.analyzer.services.llm_spend.check_budget", return_value=budget):
            res = self.client.post(self.url(old.slug), {"reason": "stuck"}, format="json")
        self.assertEqual(res.status_code, 400)
        old.refresh_from_db()
        self.assertEqual(old.status, "crawling")  # nothing changed
        self.assertEqual(AnalysisRun.objects.count(), 2)
        start.assert_not_called()


class ReleaseTests(_Base):
    def url(self, slug="acme"):
        return reverse("admin_console:kill-switch-release", kwargs={"slug": slug})

    def test_release_with_reason_and_audit(self):
        program = GrowthProgram.objects.create(
            organization=self.org, status="active", kill_switch=True, created_by_email="o@acme.com"
        )
        self.assertEqual(self.client.post(self.url(), {"reason": "x"}, format="json").status_code, 400)
        res = self.client.post(self.url(), {"reason": "customer confirmed, incident over"}, format="json")
        self.assertEqual(res.status_code, 200)
        program.refresh_from_db()
        self.assertFalse(program.kill_switch)
        self.assertEqual(
            self.client.post(self.url(), {"reason": "again please"}, format="json").status_code, 400
        )
        self.assertEqual(AdminAuditLog.objects.filter(action="kill_switch_released").count(), 1)

    def test_refused_while_safety_change_unresolved(self):
        program = GrowthProgram.objects.create(
            organization=self.org, status="active", kill_switch=True, created_by_email="o@acme.com"
        )
        with mock.patch("apps.growth_agent.services.control.safety.blocked", return_value=True):
            res = self.client.post(self.url(), {"reason": "please resume"}, format="json")
        self.assertEqual(res.status_code, 400)
        self.assertIn("safety change", res.content.decode())
        program.refresh_from_db()
        self.assertTrue(program.kill_switch)


class PayoutTests(_Base):
    def setUp(self):
        super().setUp()
        self.partner = Partner.objects.create(email="p@x.com", code="PX1", payout_details="IBAN SECRET")

    def _commission(self, payment, amount, days_old, currency="USD"):
        c = PartnerCommission.objects.create(
            partner=self.partner,
            referee_email="r@x.com",
            payment_id=payment,
            gross_amount=Decimal("100"),
            post_discount_amount=Decimal("100"),
            commission_percent_snapshot=20,
            commission_amount=Decimal(amount),
            currency=currency,
        )
        PartnerCommission.objects.filter(pk=c.pk).update(created_at=timezone.now() - timedelta(days=days_old))
        return c

    def url(self):
        return reverse("admin_console:partner-payout", kwargs={"code": "PX1"})

    def test_pays_only_locked_commissions_once(self):
        locked = self._commission("pay1", "20.00", 40)
        recent = self._commission("pay2", "15.00", 5)
        body = {"currency": "usd", "reference": "WISE-123", "reason": "December payout"}
        res = self.client.post(self.url(), body, format="json")
        self.assertEqual(res.status_code, 201, res.content)
        self.assertEqual(res.json()["amount"], "20.00")
        locked.refresh_from_db()
        recent.refresh_from_db()
        self.assertEqual((locked.status, recent.status), ("paid", "pending"))
        self.assertEqual(PartnerPayout.objects.get().reference, "WISE-123")
        self.assertNotIn("SECRET", res.content.decode())
        # Pressing again finds nothing due.
        self.assertEqual(self.client.post(self.url(), body, format="json").status_code, 400)
        self.assertEqual(PartnerPayout.objects.count(), 1)

    def test_needs_reference_reason_and_known_partner(self):
        self._commission("pay1", "20.00", 40)
        self.assertEqual(
            self.client.post(
                self.url(), {"currency": "USD", "reference": "", "reason": "pay"}, format="json"
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                self.url(), {"currency": "USD", "reference": "W-1", "reason": ""}, format="json"
            ).status_code,
            400,
        )
        res = self.client.post(
            reverse("admin_console:partner-payout", kwargs={"code": "NOPE"}),
            {"currency": "USD", "reference": "W-1", "reason": "pay"},
            format="json",
        )
        self.assertEqual(res.status_code, 404)
        self.assertEqual(PartnerPayout.objects.count(), 0)

    def test_due_list_on_referrals_page(self):
        self._commission("pay1", "20.00", 40)
        self._commission("pay2", "5.00", 2)
        due = self.client.get(reverse("admin_console:referrals")).json()["partners"]["payouts_due"]
        self.assertEqual(
            due,
            [
                {
                    "code": "PX1",
                    "name": "",
                    "method": self.partner.payout_method,
                    "currency": "USD",
                    "amount": 20.0,
                    "commissions": 1,
                }
            ],
        )


@override_settings(CACHES=LOCMEM)
class ExportRateLimitTests(_Base):
    def test_export_returns_429_past_its_budget(self):
        from rest_framework.throttling import SimpleRateThrottle

        rates = {**SimpleRateThrottle.THROTTLE_RATES, "admin_console": None, "admin_console_export": "2/hour"}
        url = reverse("admin_console:export", kwargs={"dataset": "blocks"})
        with mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES", rates):
            codes = [self.client.get(url).status_code for _ in range(3)]
            # The general console limit is separate: ordinary pages still work.
            page = self.client.get(reverse("admin_console:blocks")).status_code
        self.assertEqual(codes, [200, 200, 429])
        self.assertEqual(page, 200)
