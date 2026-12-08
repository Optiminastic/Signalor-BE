"""Phase 4: blocked-action log, alerts and the two safe actions."""

from datetime import timedelta
from unittest import mock

from django.core import mail
from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts import subscription_utils
from apps.accounts.limit_blocks import record
from apps.accounts.models import LimitBlockEvent, Subscription, User
from apps.admin_console.models import AdminAlert, AdminAuditLog
from apps.admin_console.services import alerts
from apps.admin_console.services.alerts import Finding
from apps.admin_console.services.tokens import issue_token
from apps.analyzer.models import AnalysisRun
from apps.growth_agent.models import GrowthProgram
from apps.organizations.models import Organization

LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache", "LOCATION": "phase4"}}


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
class BlockLogTests(_Base):
    def test_limit_check_records_a_block_once_per_window(self):
        Subscription.objects.create(
            email="o@acme.com", plan="starter", status="active"
        )  # 1 brand allowed, has 1
        for _ in range(3):
            reached, _msg = subscription_utils.project_limit_reached("o@acme.com")
            self.assertTrue(reached)
        events = LimitBlockEvent.objects.filter(email="o@acme.com", limit_key="brands")
        self.assertEqual(events.count(), 1)

    def test_not_recorded_when_allowed_internal_or_missing_email(self):
        Subscription.objects.create(email="new@acme.com", plan="starter", status="active")
        subscription_utils.project_limit_reached("new@acme.com")
        subscription_utils.project_limit_reached("")
        record("dev@optiminastic.com", "brands", "x")
        self.assertEqual(LimitBlockEvent.objects.count(), 0)

    def test_record_never_raises(self):
        with mock.patch(
            "apps.accounts.models.LimitBlockEvent.objects.create", side_effect=RuntimeError("db down")
        ):
            record("x@acme.com", "prompts", "limit")  # must not raise

    def test_blocks_endpoint_and_user_detail(self):
        record("o@acme.com", "prompts", "Prompt limit reached")
        record("o@acme.com", "ai_budget", "Budget used")
        data = self.client.get(reverse("admin_console:blocks")).json()
        self.assertEqual(data["total"], 2)
        self.assertEqual(data["top_accounts"][0]["email"], "o@acme.com")
        self.assertEqual(
            self.client.get(reverse("admin_console:blocks"), {"limit_key": "nope"}).status_code, 400
        )
        Subscription.objects.create(email="o@acme.com", plan="starter", status="active")
        detail = self.client.get(reverse("admin_console:user", kwargs={"email": "o@acme.com"})).json()
        self.assertEqual(len(detail["blocks"]), 2)


@override_settings(CACHES=LOCMEM, ADMIN_CONSOLE_ALERT_EMAILS=["ops@optiminastic.com"])
class AlertTests(_Base):
    def test_open_refresh_resolve_and_reopen(self):
        f = Finding("provider:x", "provider", "critical", "X exhausted", "$0")
        self.assertEqual(alerts.evaluate([f])["opened"], 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(alerts.evaluate([f])["refreshed"], 1)
        self.assertEqual(len(mail.outbox), 1)  # no repeat email while it stays open
        self.assertEqual(alerts.evaluate([])["resolved"], 1)
        self.assertEqual(alerts.evaluate([f])["opened"], 1)
        self.assertEqual(AdminAlert.objects.filter(key="provider:x").count(), 2)

    def test_info_alerts_are_not_emailed(self):
        alerts.evaluate([Finding("blocks:repeat", "blocks", "info", "Customers blocked")])
        self.assertEqual(len(mail.outbox), 0)

    def test_broken_rule_does_not_stop_others(self):
        def boom():
            raise RuntimeError("x")

        def fine():
            return [Finding("k", "t", "warning", "ok")]

        with mock.patch.object(alerts, "RULES", (boom, fine)):
            self.assertEqual([f.key for f in alerts.findings()], ["k"])

    def test_stuck_run_rule(self):
        run = AnalysisRun.objects.create(organization=self.org, url="https://acme.com", status="crawling")
        AnalysisRun.objects.filter(pk=run.pk).update(created_at=timezone.now() - timedelta(hours=3))
        self.assertTrue(any(f.key == "pipeline:stuck" for f in alerts._pipeline()))

    def test_list_acknowledge_and_audit(self):
        alerts.evaluate(
            [Finding("k1", "t", "warning", "Low"), Finding("k2", "t", "critical", "Down")], notify=False
        )
        data = self.client.get(reverse("admin_console:alerts")).json()
        self.assertEqual([a["key"] for a in data["results"]], ["k2", "k1"])  # critical first
        res = self.client.post(
            reverse("admin_console:alert-acknowledge", kwargs={"alert_id": data["results"][1]["id"]})
        )
        self.assertEqual(res.json()["acknowledged_by"], "staff@optiminastic.com")
        self.assertTrue(AdminAuditLog.objects.filter(action="alert_acknowledged", target="k1").exists())
        me = self.client.get(reverse("admin_console:me")).json()
        self.assertEqual(me["open_alerts"], {"warning": 1, "critical": 1})


class StopRunTests(_Base):
    def _run(self, status="crawling", hours=3):
        run = AnalysisRun.objects.create(
            organization=self.org, url="https://acme.com", email="o@acme.com", status=status
        )
        AnalysisRun.objects.filter(pk=run.pk).update(updated_at=timezone.now() - timedelta(hours=hours))
        run.refresh_from_db()
        return run

    def test_stops_a_silent_run_with_reason_and_audit(self):
        run = self._run()
        res = self.client.post(
            reverse("admin_console:run-stop", kwargs={"slug": run.slug}),
            {"reason": "worker died"},
            format="json",
        )
        self.assertEqual(res.status_code, 200)
        run.refresh_from_db()
        self.assertEqual(run.status, "failed")
        self.assertIn("run it again", run.error_message)
        log = AdminAuditLog.objects.get(action="run_stopped")
        self.assertEqual(log.detail["reason"], "worker died")

    def test_refuses_recent_finished_unknown_and_reasonless(self):
        url = lambda slug: reverse("admin_console:run-stop", kwargs={"slug": slug})  # noqa: E731
        fresh = self._run(hours=1)
        self.assertEqual(
            self.client.post(url(fresh.slug), {"reason": "stuck?"}, format="json").status_code, 400
        )
        done = self._run(status="complete")
        self.assertEqual(
            self.client.post(url(done.slug), {"reason": "stuck?"}, format="json").status_code, 400
        )
        self.assertEqual(self.client.post(url("nope"), {"reason": "stuck?"}, format="json").status_code, 404)
        old = self._run()
        self.assertEqual(self.client.post(url(old.slug), {"reason": ""}, format="json").status_code, 400)
        old.refresh_from_db()
        self.assertEqual(old.status, "crawling")


class KillSwitchTests(_Base):
    def test_engage_only_with_reason_and_audit(self):
        program = GrowthProgram.objects.create(
            organization=self.org, status="active", created_by_email="o@acme.com"
        )
        url = reverse("admin_console:kill-switch", kwargs={"slug": "acme"})
        self.assertEqual(self.client.post(url, {"reason": "x"}, format="json").status_code, 400)
        res = self.client.post(url, {"reason": "customer asked to stop"}, format="json")
        self.assertEqual(res.status_code, 200)
        program.refresh_from_db()
        self.assertTrue(program.kill_switch)
        self.assertEqual(self.client.post(url, {"reason": "again please"}, format="json").status_code, 400)
        self.assertEqual(AdminAuditLog.objects.filter(action="kill_switch_engaged").count(), 1)
        self.assertEqual(
            self.client.post(
                reverse("admin_console:kill-switch", kwargs={"slug": "ghost"}),
                {"reason": "stop it"},
                format="json",
            ).status_code,
            404,
        )
