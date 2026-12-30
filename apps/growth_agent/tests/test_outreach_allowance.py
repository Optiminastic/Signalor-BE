"""
The monthly allowance of AI outreach and reply drafts. The model is mocked; no network.

Run: python manage.py test apps.growth_agent.tests.test_outreach_allowance --settings=config.settings.test
"""

from datetime import timedelta
from unittest import mock

from django.test import SimpleTestCase
from django.utils import timezone

from ..models import CommunityReply, GrowthAction, ReplyGeneration
from ..services.community import writer
from ..services.execution.channel_base import ChannelOutcome
from ..services.outreach import allowance
from ..services.outreach.allowance import Allowance
from .test_api import PRO_EMAIL
from .test_community import CommunityTestCase
from .test_outreach import CH, OutreachTestCase

BEGINNERS_KEY = "reddit:abc123"
STRINGING_KEY = "reddit:qq1"
SERVICE = "apps.growth_agent.services.outreach.allowance"


def capped(cap: int):
    """Plan limits on, with this brand's plan allowing ``cap`` drafts a month."""
    return mock.patch.multiple(
        SERVICE,
        is_plan_limits_enforcement_enabled=mock.Mock(return_value=True),
        get_plan_limits=mock.Mock(return_value={allowance.LIMIT_KEY: cap}),
    )


class AllowanceValueTests(SimpleTestCase):
    def test_a_zero_cap_has_no_limit(self):
        current = Allowance(cap=0, used=99)
        self.assertFalse(current.exhausted)
        self.assertIsNone(current.remaining)

    def test_remaining_counts_down_and_stops_at_zero(self):
        self.assertEqual(Allowance(cap=5, used=3).remaining, 2)
        self.assertEqual(Allowance(cap=5, used=9).remaining, 0)

    def test_exhausted_when_used_reaches_the_cap(self):
        self.assertFalse(Allowance(cap=5, used=4).exhausted)
        self.assertTrue(Allowance(cap=5, used=5).exhausted)


class AllowanceCountTests(CommunityTestCase):
    def make_reply(self, key="reddit:x1"):
        return CommunityReply.objects.create(
            organization=self.pro_org, platform="reddit", thread_key=key, url="https://r.example/1", title="t"
        )

    def make_pitch(self, organization=None, kind=GrowthAction.Kind.SEND_OUTREACH_EMAIL):
        return GrowthAction.objects.create(
            organization=organization or self.pro_org, task=self.task, kind=kind, connector="test"
        )

    def make_draft(self, reply, age_days=0):
        generation = ReplyGeneration.objects.create(organization=self.pro_org, reply=reply, variant="help")
        stamp = timezone.now() - timedelta(days=age_days)
        ReplyGeneration.objects.filter(pk=generation.pk).update(created_at=stamp)

    def test_pitches_and_reply_drafts_share_one_count(self):
        self.make_pitch()
        self.make_draft(self.make_reply())
        self.assertEqual(allowance.drafts_used(self.pro_org), 2)

    def test_drafts_older_than_thirty_days_do_not_count(self):
        self.make_draft(self.make_reply(), age_days=31)
        self.assertEqual(allowance.drafts_used(self.pro_org), 0)

    def test_other_kinds_of_action_do_not_count(self):
        self.make_pitch(kind=GrowthAction.Kind.PUBLISH_ARTICLE)
        self.assertEqual(allowance.drafts_used(self.pro_org), 0)

    def test_another_brands_drafts_do_not_count(self):
        self.make_pitch(organization=self.other_org)
        self.assertEqual(allowance.drafts_used(self.pro_org), 0)

    def test_a_plan_without_a_cap_is_never_exhausted(self):
        self.make_pitch()
        with capped(0):
            self.assertFalse(allowance.allowance(self.pro_org).exhausted)

    def test_a_customers_plan_allows_five_by_default(self):
        self.assertEqual(allowance.monthly_cap(self.pro_org), 5)

    def test_the_plan_sets_the_cap(self):
        with capped(5):
            current = allowance.allowance(self.pro_org)
        self.assertEqual((current.cap, current.used, current.remaining), (5, 0, 5))

    def test_internal_accounts_are_never_capped(self):
        with capped(5), mock.patch(f"{SERVICE}.is_internal_email", return_value=True):
            self.assertEqual(allowance.monthly_cap(self.pro_org), 0)

    def test_limits_switched_off_means_no_cap(self):
        with capped(5), mock.patch(f"{SERVICE}.is_plan_limits_enforcement_enabled", return_value=False):
            self.assertEqual(allowance.monthly_cap(self.pro_org), 0)


class AllowanceApiTests(CommunityTestCase):
    def setUp(self):
        super().setUp()
        self.replies_url = f"{self.base}reddit/replies/"

    def post_draft(self, key=BEGINNERS_KEY):
        self._body = {"key": key, "variant": "help"}
        with mock.patch.object(writer.llm, "ask_llm", return_value="Start with a small manual press."):
            return self.signed("POST", self.replies_url, PRO_EMAIL)

    def test_the_list_shows_no_cap_when_the_plan_has_none(self):
        with capped(0):
            data = self.signed("GET", self.replies_url, PRO_EMAIL).json()
        self.assertEqual(data["monthly_allowance"], {"cap": 0, "used": 0, "remaining": None})

    def test_the_list_shows_what_is_left(self):
        with capped(5):
            self.assertEqual(self.post_draft().status_code, 200)
            data = self.signed("GET", self.replies_url, PRO_EMAIL).json()
        self.assertEqual(data["monthly_allowance"], {"cap": 5, "used": 1, "remaining": 4})

    def test_a_draft_over_the_allowance_is_refused_with_its_own_code(self):
        with capped(1):
            self.assertEqual(self.post_draft().status_code, 200)
            response = self.post_draft(STRINGING_KEY)
        self.assertEqual((response.status_code, response.json()["code"]), (429, "monthly_allowance"))
        self.assertEqual(ReplyGeneration.objects.count(), 1)

    def test_a_pitch_drafted_this_month_uses_the_same_allowance(self):
        GrowthAction.objects.create(
            organization=self.pro_org,
            task=self.task,
            kind=GrowthAction.Kind.SEND_OUTREACH_EMAIL,
            connector="test",
        )
        with capped(1):
            response = self.post_draft()
        self.assertEqual((response.status_code, response.json()["code"]), (429, "monthly_allowance"))

    def test_without_a_cap_drafting_is_unchanged(self):
        with capped(0):
            self.assertEqual(self.post_draft().status_code, 200)
            self.assertEqual(self.post_draft(STRINGING_KEY).status_code, 200)


class PitchAllowanceTests(OutreachTestCase):
    def use_up_the_allowance(self):
        GrowthAction.objects.create(
            organization=self.pro_org,
            task=self.task,
            kind=GrowthAction.Kind.SEND_OUTREACH_EMAIL,
            connector="test",
        )

    def test_a_pitch_over_the_allowance_is_not_written(self):
        self.use_up_the_allowance()
        with capped(1), mock.patch(f"{CH}.write_pitch") as write:
            outcome = self.channel.prepare(self.task)
        write.assert_not_called()
        self.assertIsInstance(outcome, ChannelOutcome)
        self.assertFalse(outcome.succeeded)
        self.assertFalse(outcome.retryable)
        self.assertFalse(outcome.external_call_made)
        self.assertIn("1 outreach and reply drafts", outcome.reason)

    def test_with_the_allowance_used_up_the_task_waits_instead_of_failing(self):
        program = self.task.cycle.program
        self.use_up_the_allowance()
        with capped(1):
            self.assertIn("1 outreach and reply drafts", self.channel.readiness(program))
        with capped(2):
            self.assertEqual(self.channel.readiness(program), "")

    def test_a_pitch_within_the_allowance_is_prepared(self):
        with capped(1):
            prepared, _ = self.prepare()
        self.assertEqual(prepared.kind, GrowthAction.Kind.SEND_OUTREACH_EMAIL)

    def test_without_a_cap_pitches_are_never_held_back(self):
        self.use_up_the_allowance()
        with capped(0):
            prepared, _ = self.prepare()
        self.assertEqual(prepared.kind, GrowthAction.Kind.SEND_OUTREACH_EMAIL)


class PlanDefaultTests(SimpleTestCase):
    def test_every_plan_on_sale_allows_five(self):
        from apps.accounts.models import PLAN_LIMITS

        caps = {plan: limits[allowance.LIMIT_KEY] for plan, limits in PLAN_LIMITS.items()}
        self.assertEqual(caps.pop("business"), 0)  # retired and internal accounts
        self.assertEqual(set(caps.values()), {5})
