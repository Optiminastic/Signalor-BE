"""AI usage: the per-call meter, its attribution, the console page and the spike alert."""

from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.accounts.models import Subscription, User
from apps.admin_console.models import AdminAlert, AdminAuditLog, AIUsageEvent
from apps.admin_console.selectors import ai_usage
from apps.admin_console.services import alerts
from apps.admin_console.services.tokens import issue_token
from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization
from core.llm import usage

CUSTOMER = "owner@acme.com"
OTHER = "other@beta.com"
LOCMEM = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
METER_ON = override_settings(AI_USAGE_TRACKING=True, AI_USAGE_SYNC=True)


def _call(**over):
    call = {
        "model": "openai/gpt-x",
        "purpose": "Site Understanding",
        "usage": {"prompt_tokens": 100, "completion_tokens": 20, "cached_tokens": 5, "cost": 0.25},
        "status": "success",
        "duration_ms": 900,
        "web_search": None,
    }
    call.update(over)
    return call


def _event(email, cost, *, feature="analysis", ago=timedelta(hours=1), ok=True, run_id=None, model="m"):
    AIUsageEvent.objects.create(
        created_at=timezone.now() - ago,
        email=email,
        feature=feature,
        cost_usd=cost,
        ok=ok,
        run_id=run_id,
        model=model,
        prompt_tokens=10,
        completion_tokens=5,
    )


@METER_ON
class MeterTests(TestCase):
    def test_attributed_block_records_account_feature_and_numbers(self):
        with usage.attributed("Owner@Acme.com", run_id=7):
            usage.record(**_call())
        e = AIUsageEvent.objects.get()
        self.assertEqual((e.email, e.run_id, e.feature), (CUSTOMER, 7, "analysis"))
        self.assertEqual((e.prompt_tokens, e.completion_tokens, e.cached_tokens), (100, 20, 5))
        self.assertEqual(e.cost_usd, 0.25)
        self.assertTrue(e.ok)

    def test_explicit_feature_and_purpose_keywords(self):
        with usage.attributed(CUSTOMER, feature="growth"):
            usage.record(**_call(purpose="Blog title"))
        usage.record(**_call(purpose="blog_agent.generate"))
        usage.record(**_call(purpose="Rank Tracker — AI engine response [gpt]"))
        usage.record(**_call(purpose="Something new"))
        self.assertEqual(
            list(AIUsageEvent.objects.order_by("id").values_list("feature", flat=True)),
            ["growth", "blog", "visibility", "other"],
        )
        self.assertEqual(AIUsageEvent.objects.order_by("id").last().email, "")  # tied to nobody

    def test_no_text_is_stored_and_failure_is_marked(self):
        usage.record(**_call(status="error", usage=None))
        e = AIUsageEvent.objects.get()
        self.assertFalse(e.ok)
        self.assertEqual(e.cost_usd, 0.0)
        field_names = {f.name for f in AIUsageEvent._meta.get_fields()}
        self.assertFalse({"prompt", "response", "system"} & field_names)

    def test_signed_in_request_user_is_the_account(self):
        user = User.objects.create_user(username="c", email=OTHER, password="x" * 12)
        request = RequestFactory().get("/")
        request.user = user

        def view(req):
            usage.record(**_call())
            return "done"

        usage.AIUsageContextMiddleware(view)(request)
        self.assertEqual(AIUsageEvent.objects.get().email, OTHER)
        # The request's context does not leak into later work on this thread.
        self.assertIsNone(usage.current())

    def test_off_switch_records_nothing(self):
        with override_settings(AI_USAGE_TRACKING=False):
            usage.record(**_call())
        self.assertFalse(AIUsageEvent.objects.exists())

    def test_a_failing_write_never_reaches_the_caller(self):
        with mock.patch.object(AIUsageEvent.objects, "bulk_create", side_effect=RuntimeError("db down")):
            usage.record(**_call())  # must not raise
        self.assertFalse(AIUsageEvent.objects.exists())

    def test_llm_client_log_call_meters_every_call(self):
        from core.llm import client

        with usage.attributed(CUSTOMER):
            client._log_call("openai/gpt-x", "GEO Chat", "p", "r", "success", 12, {"cost": 0.1})
        e = AIUsageEvent.objects.get()
        self.assertEqual((e.email, e.feature, e.duration_ms), (CUSTOMER, "chat", 12))

    def test_buffered_mode_writes_on_flush(self):
        with override_settings(AI_USAGE_SYNC=False), mock.patch.object(usage, "_ensure_writer"):
            usage.record(**_call())
            self.assertFalse(AIUsageEvent.objects.exists())
            usage.flush()
        self.assertEqual(AIUsageEvent.objects.count(), 1)


@METER_ON
class RunAttributionTests(TestCase):
    def setUp(self):
        org = Organization.objects.create(name="Acme", url="https://acme.com", slug="acme", owner_email=CUSTOMER)
        self.run = AnalysisRun.objects.create(organization=org, url="https://acme.com", email=CUSTOMER)

    def test_run_trace_lifecycle_binds_and_unbinds(self):
        from apps.analyzer.tasks import progress

        progress._start_trace(self.run)
        usage.record(**_call())
        progress._end_trace(self.run.id)
        usage.record(**_call())
        first, second = AIUsageEvent.objects.order_by("id")
        self.assertEqual((first.email, first.run_id), (CUSTOMER, self.run.id))
        self.assertEqual((second.email, second.run_id), ("", None))

    def test_for_run_tags_feature_spend(self):
        with usage.for_run(self.run, feature="fixes"):
            usage.record(**_call(purpose="anything"))
        e = AIUsageEvent.objects.get()
        self.assertEqual((e.email, e.feature, e.run_id), (CUSTOMER, "fixes", self.run.id))


class _ConsoleBase(TestCase):
    def setUp(self):
        staff = User.objects.create_user(
            username="staff", email="staff@optiminastic.com", password="x" * 12, is_staff=True
        )
        self.client = APIClient()
        self.client.credentials(HTTP_AUTHORIZATION=f"AdminToken {issue_token(staff)}")
        Subscription.objects.create(email=CUSTOMER, plan="starter", status="active")
        org = Organization.objects.create(name="Acme", url="https://acme.com", slug="acme", owner_email=CUSTOMER)
        self.run = AnalysisRun.objects.create(
            organization=org, url="https://acme.com", email=CUSTOMER, status="complete", llm_cost_usd=3.0
        )


class ConsoleAccessTests(_ConsoleBase):
    def test_requires_a_staff_token(self):
        for url in (reverse("admin_console:ai-usage"), reverse("admin_console:ai-usage-account", args=[CUSTOMER])):
            self.assertIn(APIClient().get(url).status_code, (401, 403))
            customer = User.objects.get_or_create(username="cust", defaults={"email": CUSTOMER})[0]
            client = APIClient()
            client.force_authenticate(customer)  # a customer session is not a console token
            self.assertIn(client.get(url).status_code, (401, 403))

    def test_bad_window_and_email_are_rejected(self):
        self.assertEqual(self.client.get(reverse("admin_console:ai-usage"), {"days": 5}).status_code, 400)
        self.assertEqual(
            self.client.get(reverse("admin_console:ai-usage-account", args=["not-an-email"])).status_code, 400
        )

    @override_settings(CACHES=LOCMEM)
    def test_rate_limited(self):
        from rest_framework.throttling import SimpleRateThrottle

        cache.clear()
        rates = {**SimpleRateThrottle.THROTTLE_RATES, "admin_console": "3/minute"}
        with mock.patch.object(SimpleRateThrottle, "THROTTLE_RATES", rates):
            codes = [self.client.get(reverse("admin_console:ai-usage")).status_code for _ in range(4)]
        self.assertEqual(codes, [200, 200, 200, 429])


class ConsoleDataTests(_ConsoleBase):
    def setUp(self):
        super().setUp()
        _event(CUSTOMER, 2.0, run_id=self.run.id, model="openai/gpt-x")
        _event(CUSTOMER, 1.0, feature="blog", ok=False)
        _event(OTHER, 0.5, feature="growth")
        _event("", 0.25, feature="other")
        _event(CUSTOMER, 9.0, ago=timedelta(days=40))  # outside the 30-day window

    def test_overview_totals_breakdowns_and_rows(self):
        data = self.client.get(reverse("admin_console:ai-usage")).json()
        t = data["totals"]
        self.assertEqual(t["spend_usd"], 3.75)
        self.assertEqual(t["calls"], 4)
        self.assertEqual(t["failed_calls"], 1)
        self.assertEqual(t["active_users"], 2)
        self.assertEqual(t["unattributed_usd"], 0.25)
        self.assertEqual(len(data["daily"]), 30)
        self.assertEqual(data["features"][0]["key"], "analysis")
        self.assertEqual(data["features"][0]["label"], "Analyses")
        self.assertEqual([r["email"] for r in data["results"]], [CUSTOMER, OTHER])
        top = data["results"][0]
        self.assertEqual((top["spend_usd"], top["calls"], top["analyses"]), (3.0, 2, 1))
        self.assertEqual(top["plan"], "starter")
        self.assertEqual(top["budget_spent_30d_usd"], 3.0)  # what the budget fuse counts
        self.assertFalse(data["results"][1]["known_account"])

    def test_filters_sort_and_window(self):
        url = reverse("admin_console:ai-usage")
        self.assertEqual([r["email"] for r in self.client.get(url, {"q": "beta"}).json()["results"]], [OTHER])
        self.assertEqual(
            [r["email"] for r in self.client.get(url, {"sort": "spend", "order": "asc"}).json()["results"]],
            [OTHER, CUSTOMER],
        )
        self.assertEqual(self.client.get(url, {"plan": "starter"}).json()["count"], 1)
        self.assertEqual(self.client.get(url, {"days": 90}).json()["totals"]["spend_usd"], 12.75)

    def test_account_detail_is_audited(self):
        res = self.client.get(reverse("admin_console:ai-usage-account", args=[CUSTOMER]))
        self.assertEqual(res.status_code, 200)
        data = res.json()
        self.assertEqual(data["totals"]["spend_usd"], 3.0)
        self.assertEqual({f["key"] for f in data["features"]}, {"analysis", "blog"})
        self.assertEqual(data["top_runs"][0]["slug"], self.run.slug)
        self.assertEqual(len(data["recent_calls"]), 2)
        self.assertNotIn("prompt", data["recent_calls"][0])
        self.assertEqual(data["budget"]["spent_usd"], 3.0)
        log = AdminAuditLog.objects.get(target=CUSTOMER)
        self.assertEqual(log.detail["page"], "ai_usage")

    def test_csv_export(self):
        res = self.client.get(reverse("admin_console:export", kwargs={"dataset": "ai-usage"}))
        self.assertEqual(res.status_code, 200)
        lines = res.content.decode().strip().splitlines()
        self.assertTrue(lines[0].startswith("email,plan,ai_spend_30d_usd"))
        self.assertEqual(len(lines), 3)


class SpikeTests(TestCase):
    def test_jump_over_three_times_a_usual_day(self):
        for day in range(2, 16):
            _event(CUSTOMER, 1.0, ago=timedelta(days=day))  # $1/day baseline
        _event(CUSTOMER, 3.5, ago=timedelta(hours=2))
        _event(OTHER, 1.0, ago=timedelta(days=3))
        _event(OTHER, 2.5, ago=timedelta(hours=2))  # 2.5 vs 1/14 a day, over the $2 floor
        found = ai_usage.spikes()
        self.assertEqual(found[CUSTOMER]["last_24h_usd"], 3.5)
        self.assertIn(OTHER, found)

    def test_small_or_steady_spend_is_not_a_spike(self):
        for day in range(2, 16):
            _event(CUSTOMER, 2.0, ago=timedelta(days=day))
        _event(CUSTOMER, 3.0, ago=timedelta(hours=2))  # only 1.5x
        _event(OTHER, 1.5, ago=timedelta(hours=1))  # new account under $10
        self.assertEqual(ai_usage.spikes(), {})

    def test_spike_opens_an_alert_linking_to_the_account(self):
        _event(CUSTOMER, 12.0, ago=timedelta(hours=1))
        with mock.patch.object(alerts, "RULES", (alerts._ai_spikes,)):
            alerts.evaluate(notify=False)
        alert = AdminAlert.objects.get()
        self.assertEqual(alert.key, f"ai_spike:{CUSTOMER}")
        self.assertEqual(alert.link, f"/ai-usage/{CUSTOMER}")
        self.assertIn("no earlier usage", alert.detail)
