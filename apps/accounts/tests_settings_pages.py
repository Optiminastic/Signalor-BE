"""Settings pages: only the signed-in owner reads or changes an account, and the detail
behind the plan's totals adds up to them."""

from datetime import timedelta
from unittest import mock

from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from apps.accounts import credits, email_prefs
from apps.accounts.models import (
    AccountProfile,
    AgencyMembership,
    EmailPreference,
    InvoiceRecord,
    Subscription,
    User,
)
from apps.accounts.settings_data import brands_detail, usage_detail
from apps.analyzer.models import AnalysisRun, PromptResult, PromptTrack, ScheduledAnalysis
from apps.analyzer.tests.auth_helpers import as_verified
from apps.organizations.models import BrandProfile, Organization

OWNER = "owner@acme-brand.com"
OTHER = "other@else-brand.com"


class SignInRequiredTests(TestCase):
    def test_an_email_alone_opens_nothing(self):
        for name in (
            "subscription-status",
            "usage",
            "usage-detail",
            "usage-ai",
            "invoice-list",
            "download-invoice",
            "account-type",
            "profile",
            "account-brands",
            "account-emails",
            "agency-role",
            "agency-members",
        ):
            with self.subTest(name):
                r = self.client.get(reverse(f"accounts:{name}"), {"email": OWNER})
                self.assertEqual(r.status_code, 401)

    def test_an_email_alone_changes_nothing(self):
        Subscription.objects.create(email=OWNER, status="active")
        AccountProfile.objects.create(email=OWNER, account_type="agency")
        User.objects.create(username=OWNER, email=OWNER, first_name="Tara")
        calls = [
            ("post", "terminate-account", {}),
            ("post", "cancel-termination", {}),
            ("post", "account-type", {"account_type": "agency"}),
            ("patch", "profile", {"first_name": "Mallory"}),
            ("delete", "profile-photo", {}),
            ("patch", "account-emails", {"weekly_report": False}),
            ("post", "agency-members-invite", {"member_email": OTHER}),
        ]
        for method, name, body in calls:
            with self.subTest(name):
                r = getattr(self.client, method)(
                    reverse(f"accounts:{name}"), {"email": OWNER, **body}, content_type="application/json"
                )
                self.assertIn(r.status_code, (401, 415))
        self.assertIsNone(Subscription.objects.get(email=OWNER).deactivated_at)
        self.assertEqual(User.objects.get(email=OWNER).first_name, "Tara")
        self.assertFalse(AgencyMembership.objects.exists())

    def test_naming_another_account_still_uses_your_own(self):
        User.objects.create(username=OWNER, email=OWNER, first_name="Tara")
        with as_verified(OTHER):
            self.client.patch(
                reverse("accounts:profile"),
                {"email": OWNER, "first_name": "Mallory"},
                content_type="application/json",
            )
        self.assertEqual(User.objects.get(email=OWNER).first_name, "Tara")
        self.assertEqual(User.objects.get(email=OTHER).first_name, "Mallory")

    def test_photo_upload_needs_a_sign_in(self):
        with mock.patch("apps.accounts.profile_storage.is_b2_enabled", return_value=True):
            r = self.client.post(reverse("accounts:profile-photo"), {"email": OWNER})
        self.assertEqual(r.status_code, 401)

    def test_an_invoice_only_opens_for_the_account_that_paid_it(self):
        for email, payment in ((OWNER, "pay_owner"), (OTHER, "pay_other")):
            Subscription.objects.create(email=email, status="active", last_invoice_payment_id=payment)
            InvoiceRecord.objects.create(email=email, payment_id=payment)
        url = reverse("accounts:download-invoice")
        with (
            mock.patch("apps.accounts.views.resolve_invoice_pdf", return_value=(b"%PDF", None)) as pdf,
            as_verified(OWNER),
        ):
            self.assertEqual(self.client.get(url, {"payment_id": "pay_other"}).status_code, 404)
            pdf.assert_not_called()
            self.assertEqual(self.client.get(url, {"payment_id": "pay_owner"}).status_code, 200)


class ProfileTests(TestCase):
    url = "accounts:profile"

    def _get(self):
        with as_verified(OWNER):
            return self.client.get(reverse(self.url)).json()

    def _patch(self, body):
        with as_verified(OWNER):
            return self.client.patch(reverse(self.url), body, content_type="application/json")

    def test_an_agency_edits_its_name_and_role(self):
        AccountProfile.objects.create(email=OWNER, account_type="agency", agency_name="Old", role="Founder")
        self._patch({"first_name": "Tara", "agency_name": " Shah Studio ", "role": "CEO"})
        body = self._get()
        self.assertEqual(
            (body["first_name"], body["agency_name"], body["role"]), ("Tara", "Shah Studio", "CEO")
        )
        self.assertIsNotNone(body["member_since"])

    def test_a_brand_account_keeps_no_agency_details(self):
        AccountProfile.objects.create(email=OWNER, account_type="individual")
        self.assertEqual(self._patch({"agency_name": "Shah"}).json()["updated"], [])
        self.assertEqual(self._get()["agency_name"], "")

    def test_too_long_a_phone_number_is_refused_in_words(self):
        r = self._patch({"phone_number": "9" * 33})
        self.assertEqual(
            (r.status_code, r.json()["error"]), (400, "Phone number can be up to 32 characters.")
        )

    def test_an_account_with_nothing_stored(self):
        body = self._get()
        self.assertEqual((body["first_name"], body["member_since"]), ("", None))

    def test_a_photo_is_stored_and_replaces_the_last_one(self):
        from django.core.files.uploadedfile import SimpleUploadedFile

        store = "apps.accounts.profile_storage"
        with (
            mock.patch(f"{store}.is_b2_enabled", return_value=True),
            mock.patch(f"{store}.upload_photo", return_value=("photos/new.png", None)),
            mock.patch(f"{store}.photo_url", return_value="https://cdn.example/new.png"),
            as_verified(OWNER),
        ):
            photo = SimpleUploadedFile("me.png", b"x", content_type="image/png")
            r = self.client.post(reverse("accounts:profile-photo"), {"photo": photo})
        self.assertEqual((r.status_code, r.json()["photo_url"]), (200, "https://cdn.example/new.png"))
        self.assertEqual(User.objects.get(email=OWNER).profile_photo_key, "photos/new.png")


class SettingsDataTests(TestCase):
    def setUp(self):
        self.now = timezone.now()
        self.org = Organization.objects.create(name="Acme", url="https://www.acme.com", owner_email=OWNER)
        Organization.objects.create(name="Else", url="https://else.com", owner_email=OTHER)
        self.old = self._run(days=10)
        self.new = self._run(days=3)
        # A re-analysis moves the prompts, and their older answers, onto the new run.
        self.prompt = PromptTrack.objects.create(analysis_run=self.new, prompt_text="best acme?")
        for days, engine in ((9.9, "chatgpt"), (9.9, "claude"), (2.9, "chatgpt"), (40, "claude")):
            row = PromptResult.objects.create(
                prompt_track=self.prompt, engine=engine, response_text="Acme", brand_mentioned=True
            )
            PromptResult.objects.filter(pk=row.pk).update(checked_at=self.now - timedelta(days=days))

    def _run(self, days, email=OWNER, org=None):
        run = AnalysisRun.objects.create(
            url="https://acme.com", email=email, organization=org or self.org, status="complete"
        )
        AnalysisRun.objects.filter(pk=run.pk).update(created_at=self.now - timedelta(days=days))
        run.refresh_from_db()
        return run

    def _schedule(self, **fields):
        # A new brand already has its schedule (enrollment.py).
        ScheduledAnalysis.objects.update_or_create(
            organization=self.org,
            email=OWNER,
            defaults={"url": self.org.url, "next_run_at": self.now, **fields},
        )

    def test_each_analysis_gets_the_answers_collected_after_it_started(self):
        self._run(days=50)
        data = usage_detail(OWNER)
        self.assertEqual(
            [(r["slug"], r["answers"]) for r in data["runs"]], [(self.new.slug, 1), (self.old.slug, 2)]
        )
        self.assertEqual(sum(d["answers"] for d in data["daily"]), 3)
        self.assertEqual(data["brands"][0]["domain"], "acme.com")

    def test_the_list_is_as_long_as_the_plan_total(self):
        with as_verified(OWNER):
            total = self.client.get(reverse("accounts:usage")).json()["usage"]["analyses_30d"]
        self.assertEqual(len(usage_detail(OWNER)["runs"]), total)

    def test_another_account_sees_none_of_it(self):
        data = usage_detail(OTHER)
        self.assertEqual((data["runs"], data["daily"], data["brands"]), ([], [], []))

    def test_brands_show_usage_schedule_and_setup(self):
        self._schedule(frequency="weekly", is_active=True)
        BrandProfile.objects.create(organization=self.org, status="approved")
        (row,) = brands_detail(OWNER)
        self.assertEqual((row["name"], row["analyses"], row["prompts"]), ("Acme", 2, 1))
        self.assertEqual(row["visibility"], 100.0)
        self.assertEqual(row["visibility_trend"][-1]["value"], row["visibility"])

    def test_the_trend_follows_what_the_answers_said_at_the_time(self):
        newest = PromptResult.objects.filter(prompt_track=self.prompt, engine="chatgpt").latest("checked_at")
        PromptResult.objects.filter(pk=newest.pk).update(brand_mentioned=False)
        (row,) = brands_detail(OWNER)
        values = [p["value"] for p in row["visibility_trend"]]
        # Last week both engines named the brand; now ChatGPT's newest answer doesn't.
        self.assertEqual(values[-2:], [100.0, 50.0])
        self.assertEqual(row["visibility"], 50.0)

    def test_schedule_and_profile_status(self):
        self._schedule(frequency="weekly", is_active=True)
        BrandProfile.objects.create(organization=self.org, status="approved")
        (row,) = brands_detail(OWNER)
        self.assertEqual((row["frequency"], row["profile_status"], row["apps"]), ("weekly", "approved", []))
        self.assertEqual(row["last_analysis_at"], self.new.created_at)

    def test_a_paused_schedule_has_no_next_analysis(self):
        self._schedule(is_active=False)
        self.assertIsNone(brands_detail(OWNER)[0]["next_analysis_at"])

    def test_a_new_account_gets_empty_lists(self):
        self.assertEqual(brands_detail("new@acme.com"), [])
        self.assertEqual(usage_detail("new@acme.com")["runs"], [])


class CreditSourceTests(TestCase):
    def test_a_plan_grant_names_its_payment(self):
        with self.settings(PLAN_MONTHLY_CREDITS={"agency": 200}):
            credits.grant_plan_credits(OWNER, "agency", "pay_1")
        credits.adjust_by_staff(OWNER, 5, reason="hello", actor="s@x.com")
        staff, grant = credits.history(OWNER)
        self.assertEqual((grant["payment_id"], grant["order"]), ("pay_1", None))
        self.assertEqual((staff["payment_id"], staff["order"]), ("", None))


class EmailPreferenceTests(TestCase):
    url = "accounts:account-emails"

    def _patch(self, body):
        with as_verified(OWNER):
            return self.client.patch(reverse(self.url), body, content_type="application/json")

    def test_everything_is_on_until_turned_off(self):
        self.assertTrue(email_prefs.wants(OWNER, email_prefs.WEEKLY_REPORT))
        r = self._patch({"weekly_report": False})
        self.assertEqual([e["enabled"] for e in r.json()["emails"]], [False, True])
        self.assertFalse(email_prefs.wants(OWNER.upper(), email_prefs.WEEKLY_REPORT))
        self.assertTrue(email_prefs.wants(OTHER, email_prefs.WEEKLY_REPORT))

    def test_only_true_or_false_is_accepted(self):
        for body in ({}, {"weekly_report": "no"}, {"unknown": False}):
            self.assertEqual(self._patch(body).status_code, 400)
        self.assertFalse(EmailPreference.objects.exists())

    def test_the_weekly_command_skips_who_turned_it_off_and_records_the_rest(self):
        from django.core.management import call_command

        for email in (OWNER, OTHER):
            AnalysisRun.objects.create(url="https://acme.com", email=email, status="complete")
        email_prefs.set_choices(OWNER, {"weekly_report": False})
        path = "apps.analyzer.management.commands.send_weekly_emails.send_weekly_email"
        with mock.patch(path, return_value=True) as send:
            call_command("send_weekly_emails", verbosity=0)
        self.assertEqual([c.args[0] for c in send.call_args_list], [OTHER])
        self.assertIsNotNone(EmailPreference.objects.get(email=OTHER).weekly_report_sent_at)
        self.assertIsNone(EmailPreference.objects.get(email=OWNER).weekly_report_sent_at)

    def test_no_analysis_email_when_turned_off(self):
        from apps.analyzer.scheduled_runs import _sync_tasks_and_notify

        org = Organization.objects.create(name="Acme", url="https://acme.com", owner_email=OWNER)
        run = AnalysisRun.objects.create(url=org.url, email=OWNER, organization=org, status="complete")
        schedule = ScheduledAnalysis(organization=org, email=OWNER, url=org.url)
        with mock.patch("apps.analyzer.action_sync.materialize_run_actions", return_value=(0, 0)):
            _sync_tasks_and_notify(schedule, run, None)
            self.assertEqual(len(mail.outbox), 1)
            email_prefs.set_choices(OWNER, {"analysis_finished": False})
            _sync_tasks_and_notify(schedule, run, None)
        self.assertEqual(len(mail.outbox), 1)
