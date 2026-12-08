"""Per-account usage limit overrides (UsageLimitOverride).

An override replaces ONE plan allowance for ONE account. These tests pin that
every enforcement path reads it, that expired rows are ignored, that the shared
PLAN_LIMITS dicts are never mutated, and that internal accounts stay uncapped.
"""

import os
from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from apps.accounts.models import PLAN_LIMITS, AccountProfile, Subscription, UsageLimitOverride
from apps.accounts.subscription_utils import (
    effective_max_projects,
    get_plan_limits,
    project_limit_reached,
    prompt_limit_reached,
)
from apps.organizations.models import Organization

EMAIL = "owner@acme.com"
ENFORCE = {"ENFORCE_PLAN_LIMITS": "true"}


def _override(key, value, email=EMAIL, expires_at=None):
    return UsageLimitOverride.objects.create(
        email=email,
        limit_key=key,
        value=value,
        reason="test",
        expires_at=expires_at,
        created_by_email="staff@optiminastic.com",
    )


class GetPlanLimitsOverrideTests(TestCase):
    def setUp(self):
        Subscription.objects.create(email=EMAIL, plan="starter", status="active")

    def test_no_override_returns_plan_limits(self):
        self.assertEqual(get_plan_limits(EMAIL)["max_prompts"], PLAN_LIMITS["starter"]["max_prompts"])

    def test_override_replaces_only_that_limit(self):
        _override("max_prompts", 40)
        limits = get_plan_limits(EMAIL)
        self.assertEqual(limits["max_prompts"], 40)
        self.assertIsInstance(limits["max_prompts"], int)
        self.assertEqual(limits["max_analyses_per_month"], PLAN_LIMITS["starter"]["max_analyses_per_month"])

    def test_override_never_mutates_shared_plan_dict(self):
        before = PLAN_LIMITS["starter"]["max_prompts"]
        _override("max_prompts", 99)
        get_plan_limits(EMAIL)
        self.assertEqual(PLAN_LIMITS["starter"]["max_prompts"], before)

    def test_llm_budget_override_is_float(self):
        _override("max_llm_spend_usd", 60.5)
        self.assertEqual(get_plan_limits(EMAIL)["max_llm_spend_usd"], 60.5)

    def test_expired_override_is_ignored(self):
        _override("max_prompts", 40, expires_at=timezone.now() - timedelta(minutes=1))
        self.assertEqual(get_plan_limits(EMAIL)["max_prompts"], PLAN_LIMITS["starter"]["max_prompts"])

    def test_future_expiry_still_applies(self):
        _override("max_prompts", 40, expires_at=timezone.now() + timedelta(days=1))
        self.assertEqual(get_plan_limits(EMAIL)["max_prompts"], 40)

    def test_override_is_scoped_to_its_email(self):
        _override("max_prompts", 40, email="someone-else@acme.com")
        self.assertEqual(get_plan_limits(EMAIL)["max_prompts"], PLAN_LIMITS["starter"]["max_prompts"])

    def test_email_lookup_is_case_insensitive(self):
        _override("max_prompts", 40)
        self.assertEqual(get_plan_limits("Owner@ACME.com")["max_prompts"], 40)

    def test_internal_accounts_ignore_overrides(self):
        _override("max_prompts", 1, email="dev@optiminastic.com")
        self.assertEqual(
            get_plan_limits("dev@optiminastic.com")["max_prompts"], PLAN_LIMITS["business"]["max_prompts"]
        )


@mock.patch.dict(os.environ, ENFORCE)
class PromptLimitOverrideTests(TestCase):
    def setUp(self):
        Subscription.objects.create(email=EMAIL, plan="starter", status="active")

    def test_raised_prompt_override_allows(self):
        _override("max_prompts", 500)
        reached, _ = prompt_limit_reached(EMAIL)
        self.assertFalse(reached)


class BrandOverrideTests(TestCase):
    def test_individual_is_single_brand_without_override(self):
        Organization.objects.create(name="A", url="https://a.com", slug="a", owner_email=EMAIL)
        self.assertEqual(effective_max_projects(EMAIL), 1)
        reached, _ = project_limit_reached(EMAIL)
        self.assertTrue(reached)

    def test_brand_override_lets_individual_add_more(self):
        Organization.objects.create(name="A", url="https://a.com", slug="a", owner_email=EMAIL)
        _override("max_brands", 3)
        self.assertEqual(effective_max_projects(EMAIL), 3)
        reached, _ = project_limit_reached(EMAIL)
        self.assertFalse(reached)

    def test_brand_override_still_caps(self):
        _override("max_brands", 2)
        for i in range(2):
            Organization.objects.create(
                name=f"B{i}", url=f"https://b{i}.com", slug=f"b{i}", owner_email=EMAIL
            )
        reached, message = project_limit_reached(EMAIL)
        self.assertTrue(reached)
        self.assertIn("2 brand", message)

    def test_brand_override_applies_to_agency(self):
        AccountProfile.objects.create(email=EMAIL, account_type="agency")
        Subscription.objects.create(email=EMAIL, plan="agency", status="active")
        _override("max_brands", 12)
        self.assertEqual(effective_max_projects(EMAIL), 12)

    def test_zero_brand_override_means_uncapped(self):
        _override("max_brands", 0)
        self.assertGreater(effective_max_projects(EMAIL), 100)
