# Seven-day free trial, backend Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A first-time subscriber starts Self-Serve Brand or Agency per-brand with 7 free days, and the card is charged automatically on day 8.

**Architecture:** One new module `apps/accounts/trial.py` holds the switch, the eligibility rule and two pure payload helpers.
`CreateCheckoutSessionView` adds Dodo's `subscription_data.trial_period_days` for eligible accounts.
`DodoWebhookView` records a trial start as `trialing` without any paid side effects, and runs those side effects once when the first real charge arrives.
The whole feature is off until `TRIAL_PERIOD_DAYS` is set.

**Tech Stack:** Django 5.2, DRF, dodopayments SDK 1.94.0, Django `TestCase`.

Spec: `docs/superpowers/specs/2026-12-18-seven-day-free-trial-design.md`.
The frontend is a separate plan in the frontend repo, written after this one ships.

## Global Constraints

- Switch: env var `TRIAL_PERIOD_DAYS`, default off, valid range 1 to 30 days, anything else means off.
- Eligible: no Dodo subscription id, no Dodo customer id and no legacy Stripe ids on the `Subscription` row, and not an internal email.
- Eligibility is derived server-side from the verified email, never from a request field.
- A trial start creates no invoice record, no plan credits, no billing emails, no partner commission and no referral reward.
- The first real charge runs those side effects exactly once, in whichever order Dodo delivers its events.
- A zero-amount `payment.succeeded` is a trial start and must not change status.
- `subscription.active` with the trial flag after the first charge is a normal activation.
- No em dashes in code, docs or commit messages.
- No AI attribution in commit messages.
- Test command: `python -X utf8 manage.py test apps.accounts.tests_trial --settings=config.settings.test --noinput`.
- Lint command: `/c/Users/mrido/Optiminastic/ranking/ranking-be/venv/Scripts/ruff.exe check apps/accounts` and `... format --check apps/accounts/trial.py apps/accounts/tests_trial.py`.

---

### Task 1: Trial switch, eligibility and payload helpers

**Files:**
- Create: `apps/accounts/trial.py`
- Create: `apps/accounts/tests_trial.py`

**Interfaces:**
- Produces: `trial_period_days() -> int`, `is_trial_eligible(email: str) -> bool`, `trial_days_for(email: str) -> int`, `payment_amount(data: dict) -> int | None`, `period_end(data: dict) -> datetime | None`, `is_trial_start(metadata: object, sub: Subscription) -> bool`.

- [ ] **Step 1: Write the failing tests**

Create `apps/accounts/tests_trial.py`:

```python
"""Seven-day free trial: switch, eligibility, checkout, webhooks and status API."""

import os
from unittest import mock

from django.test import TestCase

from apps.accounts import trial
from apps.accounts.models import Subscription

BUYER = "buyer@acme-brand.com"
INTERNAL = "devops@optiminastic.com"


class TrialSwitchTests(TestCase):
    def _days(self, value):
        with mock.patch.dict(os.environ, {"TRIAL_PERIOD_DAYS": value}):
            return trial.trial_period_days()

    def test_unset_or_blank_means_off(self):
        self.assertEqual(self._days(""), 0)

    def test_seven_means_seven(self):
        self.assertEqual(self._days("7"), 7)

    def test_garbage_zero_negative_and_too_long_mean_off(self):
        for value in ("abc", "0", "-3", "31", "7.5"):
            self.assertEqual(self._days(value), 0, value)


class TrialEligibilityTests(TestCase):
    def test_new_email_is_eligible(self):
        self.assertTrue(trial.is_trial_eligible(BUYER))

    def test_email_case_and_spaces_are_normalised(self):
        self.assertTrue(trial.is_trial_eligible("  Buyer@Acme-Brand.com "))

    def test_unpaid_row_without_billing_ids_is_eligible(self):
        Subscription.objects.create(email=BUYER, status=Subscription.Status.UNPAID)
        self.assertTrue(trial.is_trial_eligible(BUYER))

    def test_dodo_subscription_id_blocks(self):
        Subscription.objects.create(email=BUYER, payment_subscription_id="sub_1")
        self.assertFalse(trial.is_trial_eligible(BUYER))

    def test_dodo_customer_id_blocks(self):
        Subscription.objects.create(email=BUYER, payment_customer_id="cus_1")
        self.assertFalse(trial.is_trial_eligible(BUYER))

    def test_legacy_stripe_customer_blocks(self):
        Subscription.objects.create(email=BUYER, stripe_customer_id="cus_old")
        self.assertFalse(trial.is_trial_eligible(BUYER))

    def test_internal_and_empty_emails_are_not_eligible(self):
        self.assertFalse(trial.is_trial_eligible(INTERNAL))
        self.assertFalse(trial.is_trial_eligible(""))

    def test_trial_days_for_needs_the_switch_and_eligibility(self):
        with mock.patch.dict(os.environ, {"TRIAL_PERIOD_DAYS": "7"}):
            self.assertEqual(trial.trial_days_for(BUYER), 7)
            self.assertEqual(trial.trial_days_for(INTERNAL), 0)
        with mock.patch.dict(os.environ, {"TRIAL_PERIOD_DAYS": ""}):
            self.assertEqual(trial.trial_days_for(BUYER), 0)


class PayloadHelperTests(TestCase):
    def test_payment_amount_reads_payment_fields_only(self):
        self.assertEqual(trial.payment_amount({"total_amount": 7999}), 7999)
        self.assertEqual(trial.payment_amount({"amount": "0"}), 0)
        self.assertIsNone(trial.payment_amount({"recurring_pre_tax_amount": 7999}))
        self.assertIsNone(trial.payment_amount({"total_amount": True}))
        self.assertIsNone(trial.payment_amount({}))

    def test_period_end_parses_or_returns_none(self):
        parsed = trial.period_end({"next_billing_date": "2026-12-25T00:00:00Z"})
        self.assertEqual((parsed.year, parsed.month, parsed.day), (2026, 12, 25))
        self.assertIsNone(trial.period_end({"next_billing_date": "not a date"}))
        self.assertIsNone(trial.period_end({}))

    def test_is_trial_start_needs_the_flag_and_no_prior_charge(self):
        fresh = Subscription(email=BUYER, status=Subscription.Status.UNPAID)
        self.assertTrue(trial.is_trial_start({"trial": "1"}, fresh))
        self.assertFalse(trial.is_trial_start({}, fresh))
        self.assertFalse(trial.is_trial_start("not a dict", fresh))
        charged = Subscription(
            email=BUYER, status=Subscription.Status.ACTIVE, last_invoice_payment_id="pay_1"
        )
        self.assertFalse(trial.is_trial_start({"trial": "1"}, charged))
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 manage.py test apps.accounts.tests_trial --settings=config.settings.test --noinput`
Expected: ERROR, `cannot import name 'trial' from 'apps.accounts'`.

- [ ] **Step 3: Write the module**

Create `apps/accounts/trial.py`:

```python
"""Seven-day free trial: the on/off switch, who may start one, and payload helpers.

The switch is read at call time so a Coolify change plus a restart is enough,
and tests can patch the environment.
"""

from __future__ import annotations

import os
from datetime import datetime

from dateutil.parser import parse as parse_date

from .models import Subscription
from .subscription_utils import is_internal_email

TRIAL_ENV = "TRIAL_PERIOD_DAYS"
MAX_TRIAL_DAYS = 30
TRIAL_METADATA_KEY = "trial"
TRIAL_METADATA_VALUE = "1"
# Payment fields only. ``recurring_pre_tax_amount`` is the plan price and is
# present on a trial start that charged nothing, so it must not count.
PAYMENT_AMOUNT_KEYS = ("total_amount", "amount")


def trial_period_days() -> int:
    """Configured trial length, or 0 when trials are off or the value is invalid."""
    raw = os.getenv(TRIAL_ENV, "").strip()
    try:
        days = int(raw)
    except ValueError:
        return 0
    return days if 0 < days <= MAX_TRIAL_DAYS else 0


def is_trial_eligible(email: str) -> bool:
    """True for an account that has never had a Dodo or legacy Stripe subscription."""
    email = (email or "").strip().lower()
    if not email or is_internal_email(email):
        return False
    sub = Subscription.objects.filter(email=email).first()
    if sub is None:
        return True
    billing_ids = (
        sub.payment_subscription_id,
        sub.payment_customer_id,
        sub.stripe_subscription_id,
        sub.stripe_customer_id,
    )
    return not any(billing_ids)


def trial_days_for(email: str) -> int:
    """Trial length to offer this account, 0 when none."""
    days = trial_period_days()
    return days if days and is_trial_eligible(email) else 0


def payment_amount(data: dict) -> int | None:
    """Amount charged in minor units, or None when the payload does not say."""
    for key in PAYMENT_AMOUNT_KEYS:
        value = data.get(key)
        if isinstance(value, bool):
            continue
        if isinstance(value, int | float):
            return int(value)
        if isinstance(value, str) and value.strip().isdigit():
            return int(value.strip())
    return None


def period_end(data: dict) -> datetime | None:
    """The webhook's ``next_billing_date`` as a datetime, or None."""
    raw = data.get("next_billing_date")
    if not raw:
        return None
    try:
        return parse_date(raw)
    except (ValueError, TypeError):
        return None


def is_trial_start(metadata: object, sub: Subscription) -> bool:
    """True for the first event of a trial checkout, before any money has moved.

    The trial flag stays on the subscription's metadata for good, so it alone is
    not enough: once a charge has landed, a later ``subscription.active`` (for
    example after a payment hold) is a normal activation.
    """
    if not isinstance(metadata, dict) or metadata.get(TRIAL_METADATA_KEY) != TRIAL_METADATA_VALUE:
        return False
    return sub.status != Subscription.Status.ACTIVE and not sub.last_invoice_payment_id
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -X utf8 manage.py test apps.accounts.tests_trial --settings=config.settings.test --noinput`
Expected: `OK`.

- [ ] **Step 5: Commit**

```bash
git add apps/accounts/trial.py apps/accounts/tests_trial.py
git commit -m "feat(billing): trial switch, eligibility and webhook payload helpers"
```

---

### Task 2: Trial checkout

**Files:**
- Modify: `apps/accounts/views.py` (imports near line 38, checkout block lines 231-270)
- Modify: `apps/accounts/tests_trial.py`

**Interfaces:**
- Consumes: `trial.trial_days_for(email) -> int`, `trial.TRIAL_METADATA_KEY`, `trial.TRIAL_METADATA_VALUE`.
- Produces: create-checkout response gains `trial_days: int`.

- [ ] **Step 1: Write the failing tests**

Append to `apps/accounts/tests_trial.py`:

```python
from django.urls import reverse


def _fake_dodo():
    session = mock.Mock()
    session.checkout_url = "https://checkout.dodopayments.test/session"
    client = mock.Mock()
    client.checkout_sessions.create.return_value = session
    return client


@mock.patch.dict(
    os.environ,
    {"DODO_PRODUCT_ID_STARTER": "prod_starter", "DODO_PRODUCT_ID_AGENCY": "prod_agency"},
    clear=False,
)
class TrialCheckoutTests(TestCase):
    def setUp(self):
        self.url = reverse("accounts:create-checkout")

    def _checkout(self, trial_days: str, **payload):
        dodo = _fake_dodo()
        env = {"TRIAL_PERIOD_DAYS": trial_days}
        with mock.patch.dict(os.environ, env), mock.patch(
            "apps.accounts.views._get_dodo", return_value=dodo
        ):
            resp = self.client.post(self.url, payload, content_type="application/json")
        return resp, dodo.checkout_sessions.create.call_args.kwargs

    def test_eligible_account_gets_a_seven_day_trial(self):
        resp, kwargs = self._checkout("7", email=BUYER, plan="starter")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(kwargs["subscription_data"], {"trial_period_days": 7})
        self.assertEqual(kwargs["metadata"]["trial"], "1")
        self.assertEqual(resp.json()["trial_days"], 7)

    def test_agency_plan_also_gets_the_trial(self):
        _, kwargs = self._checkout("7", email=BUYER, plan="agency")
        self.assertEqual(kwargs["subscription_data"], {"trial_period_days": 7})

    def test_no_trial_when_the_switch_is_off(self):
        resp, kwargs = self._checkout("", email=BUYER, plan="starter")
        self.assertNotIn("subscription_data", kwargs)
        self.assertNotIn("trial", kwargs["metadata"])
        self.assertEqual(resp.json()["trial_days"], 0)

    def test_returning_subscriber_pays_from_day_one(self):
        Subscription.objects.create(email=BUYER, payment_subscription_id="sub_old")
        _, kwargs = self._checkout("7", email=BUYER, plan="starter")
        self.assertNotIn("subscription_data", kwargs)

    def test_internal_email_gets_no_trial(self):
        _, kwargs = self._checkout("7", email=INTERNAL, plan="starter")
        self.assertNotIn("subscription_data", kwargs)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 manage.py test apps.accounts.tests_trial.TrialCheckoutTests --settings=config.settings.test --noinput`
Expected: FAIL, `KeyError: 'subscription_data'` and `KeyError: 'trial_days'`.

- [ ] **Step 3: Implement**

In `apps/accounts/views.py`, add after the `from .subscription_utils import ...` line:

```python
from .trial import TRIAL_METADATA_KEY, TRIAL_METADATA_VALUE, trial_days_for
```

Replace the block that builds `checkout_kwargs` and the final response. Find:

```python
            if discount_code_to_apply:
                checkout_kwargs["discount_code"] = discount_code_to_apply
```

and insert before it:

```python
            trial_days = trial_days_for(email)
            if trial_days:
                checkout_kwargs["subscription_data"] = {"trial_period_days": trial_days}
                checkout_kwargs["metadata"][TRIAL_METADATA_KEY] = TRIAL_METADATA_VALUE
```

Then replace:

```python
            return Response({"checkout_url": checkout_url})
```

with:

```python
            return Response({"checkout_url": checkout_url, "trial_days": trial_days})
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -X utf8 manage.py test apps.accounts.tests_trial apps.accounts.tests_payments --settings=config.settings.test --noinput`
Expected: `OK`.

- [ ] **Step 5: Commit**

```bash
git add apps/accounts/views.py apps/accounts/tests_trial.py
git commit -m "feat(billing): start eligible checkouts with a free trial"
```

---

### Task 3: Trial start webhook

**Files:**
- Modify: `apps/accounts/views.py` (`DodoWebhookView._handle_subscription_active`, line ~760)
- Modify: `apps/accounts/tests_trial.py`

**Interfaces:**
- Consumes: `trial.is_trial_start(metadata, sub)`, `trial.period_end(data)`.
- Produces: `DodoWebhookView._handle_trial_started(self, data: dict, sub: Subscription) -> None`.

- [ ] **Step 1: Write the failing tests**

Append to `apps/accounts/tests_trial.py`:

```python
import json

from apps.accounts.models import InvoiceRecord
from apps.accounts.tests_payments import WEBHOOK_SECRET, _sign
from apps.accounts.views import DodoWebhookView

PAID_SIDE_EFFECTS = (
    "_grant_plan_credits",
    "_queue_billing_emails",
    "_save_invoice_record",
    "_record_partner_commission",
)


def _event(type_, *, plan="starter", trial=False, payment_id="", amount=None):
    data = {
        "subscription_id": "sub_trial_1",
        "customer": {"customer_id": "cus_trial_1", "email": BUYER},
        "metadata": {"email": BUYER, "plan": plan, **({"trial": "1"} if trial else {})},
        "next_billing_date": "2026-12-25T00:00:00Z",
    }
    if payment_id:
        data["payment_id"] = payment_id
    if amount is not None:
        data["total_amount"] = amount
    return json.dumps({"type": type_, "data": data}).encode()


@mock.patch.dict(os.environ, {"DODO_WEBHOOK_SECRET": WEBHOOK_SECRET})
class WebhookTestCase(TestCase):
    """Posts signed events with every paid side effect replaced by a mock."""

    def setUp(self):
        self.url = reverse("accounts:dodo-webhook")
        self.sequence = 0
        self.fx = {}
        for name in PAID_SIDE_EFFECTS:
            patcher = mock.patch.object(DodoWebhookView, name)
            self.fx[name] = patcher.start()
            self.addCleanup(patcher.stop)
        referee = mock.patch("apps.referrals.services.on_referee_first_payment")
        self.fx["referee"] = referee.start()
        self.addCleanup(referee.stop)

    def post(self, body: bytes):
        self.sequence += 1
        headers = _sign(body, msg_id=f"msg_{self.sequence}")
        return self.client.post(self.url, body, content_type="application/json", **headers)

    def sub(self) -> Subscription:
        return Subscription.objects.get(email=BUYER)

    def assert_no_paid_side_effects(self):
        for name, fake in self.fx.items():
            fake.assert_not_called()


class TrialStartWebhookTests(WebhookTestCase):
    def test_trial_start_is_trialing_with_no_paid_side_effects(self):
        resp = self.post(_event("subscription.active", trial=True))
        self.assertEqual(resp.status_code, 200)
        sub = self.sub()
        self.assertEqual(sub.status, "trialing")
        self.assertTrue(sub.is_active)
        self.assertEqual(sub.plan, "starter")
        self.assertEqual(sub.payment_subscription_id, "sub_trial_1")
        self.assertEqual(sub.current_period_end.day, 25)
        self.assertEqual(InvoiceRecord.objects.count(), 0)
        self.assert_no_paid_side_effects()

    def test_replayed_trial_start_is_harmless(self):
        body = _event("subscription.active", trial=True)
        self.post(body)
        self.post(body)
        self.assertEqual(self.sub().status, "trialing")
        self.assert_no_paid_side_effects()

    def test_activation_without_the_trial_flag_is_unchanged(self):
        self.post(_event("subscription.active", payment_id="pay_1"))
        self.assertEqual(self.sub().status, "active")
        self.fx["_grant_plan_credits"].assert_called_once()
        self.fx["referee"].assert_called_once()

    def test_trial_flag_after_the_first_charge_is_a_normal_activation(self):
        Subscription.objects.create(
            email=BUYER, status="active", last_invoice_payment_id="pay_1", plan="starter"
        )
        self.post(_event("subscription.active", trial=True, payment_id="pay_2"))
        self.assertEqual(self.sub().status, "active")
        self.fx["_save_invoice_record"].assert_called_once()
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 manage.py test apps.accounts.tests_trial.TrialStartWebhookTests --settings=config.settings.test --noinput`
Expected: FAIL, `test_trial_start_is_trialing_with_no_paid_side_effects` sees status `active`.

- [ ] **Step 3: Implement**

In `apps/accounts/views.py`, extend the trial import:

```python
from .trial import (
    TRIAL_METADATA_KEY,
    TRIAL_METADATA_VALUE,
    is_trial_start,
    period_end,
    trial_days_for,
)
```

In `_handle_subscription_active`, directly after `sub, _ = Subscription.objects.get_or_create(email=email)`, insert:

```python
        if is_trial_start(data.get("metadata", {}), sub):
            self._handle_trial_started(data, sub)
            return
```

Add the new method directly above `_handle_subscription_renewed`:

```python
    def _handle_trial_started(self, data, sub):
        """A trial checkout completed: access starts now, billing starts on day 8.

        Nothing has been charged, so none of the paid-purchase side effects run
        here. They run once from ``_complete_trial`` when the first real charge lands.
        """
        sub.payment_subscription_id = data.get("subscription_id", sub.payment_subscription_id)
        sub.payment_customer_id = data.get("customer", {}).get("customer_id", sub.payment_customer_id)
        sub.status = Subscription.Status.TRIALING
        metadata = data.get("metadata", {})
        if metadata.get("plan") in KNOWN_PLANS:
            sub.plan = metadata["plan"]
        trial_ends = period_end(data)
        if trial_ends:
            sub.current_period_end = trial_ends
        sub.save(
            update_fields=[
                "payment_subscription_id",
                "payment_customer_id",
                "status",
                "current_period_end",
                "plan",
            ]
        )
        logger.info("Trial started for %s (plan=%s)", sub.email, sub.plan)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -X utf8 manage.py test apps.accounts.tests_trial apps.accounts.tests_payments --settings=config.settings.test --noinput`
Expected: `OK`.

- [ ] **Step 5: Commit**

```bash
git add apps/accounts/views.py apps/accounts/tests_trial.py
git commit -m "feat(billing): record a trial start as trialing without paid side effects"
```

---

### Task 4: First real charge

**Files:**
- Modify: `apps/accounts/views.py` (`_handle_subscription_renewed`, `_handle_payment_succeeded`)
- Modify: `apps/accounts/tests_trial.py`

**Interfaces:**
- Consumes: `trial.payment_amount(data)`.
- Produces: `DodoWebhookView._complete_trial(self, sub: Subscription, data: dict, *, charged: bool) -> bool`, true only on the `trialing` to `active` transition.

- [ ] **Step 1: Write the failing tests**

Append to `apps/accounts/tests_trial.py`:

```python
class FirstChargeWebhookTests(WebhookTestCase):
    def setUp(self):
        super().setUp()
        Subscription.objects.create(
            email=BUYER, status="trialing", plan="starter", payment_subscription_id="sub_trial_1"
        )

    def test_renewed_completes_the_trial_and_runs_first_payment_effects_once(self):
        self.post(_event("subscription.renewed", payment_id="pay_first"))
        self.assertEqual(self.sub().status, "active")
        self.fx["referee"].assert_called_once_with(BUYER)
        self.fx["_record_partner_commission"].assert_called_once()
        self.assertIs(self.fx["_queue_billing_emails"].call_args.kwargs["is_renewal"], False)
        self.fx["_grant_plan_credits"].assert_called_once()

    def test_renewed_on_an_active_subscription_is_still_a_renewal(self):
        Subscription.objects.filter(email=BUYER).update(status="active")
        self.post(_event("subscription.renewed", payment_id="pay_2"))
        self.fx["referee"].assert_not_called()
        self.fx["_record_partner_commission"].assert_not_called()
        self.assertIs(self.fx["_queue_billing_emails"].call_args.kwargs["is_renewal"], True)

    def test_zero_amount_payment_during_a_trial_changes_nothing(self):
        self.post(_event("payment.succeeded", payment_id="pay_zero", amount=0))
        self.assertEqual(self.sub().status, "trialing")
        self.assertEqual(InvoiceRecord.objects.count(), 0)
        self.assertEqual(self.sub().last_invoice_payment_id, "")

    def test_payment_without_an_amount_during_a_trial_changes_nothing(self):
        self.post(_event("payment.succeeded", payment_id="pay_unknown"))
        self.assertEqual(self.sub().status, "trialing")

    def test_charged_payment_completes_the_trial(self):
        self.post(_event("payment.succeeded", payment_id="pay_first", amount=7999))
        self.assertEqual(self.sub().status, "active")
        self.fx["referee"].assert_called_once_with(BUYER)
        self.fx["_record_partner_commission"].assert_called_once()

    def test_payment_then_renewed_runs_first_payment_effects_only_once(self):
        self.post(_event("payment.succeeded", payment_id="pay_first", amount=7999))
        self.post(_event("subscription.renewed", payment_id="pay_first"))
        self.assertEqual(self.sub().status, "active")
        self.fx["referee"].assert_called_once()
        self.fx["_record_partner_commission"].assert_called_once()

    def test_payment_without_an_amount_still_activates_a_non_trial_subscription(self):
        Subscription.objects.filter(email=BUYER).update(status="unpaid")
        self.post(_event("payment.succeeded", payment_id="pay_legacy"))
        self.assertEqual(self.sub().status, "active")
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 manage.py test apps.accounts.tests_trial.FirstChargeWebhookTests --settings=config.settings.test --noinput`
Expected: FAIL, the referee hook and partner commission are not called on `subscription.renewed`.

- [ ] **Step 3: Implement**

In `apps/accounts/views.py`, add `payment_amount` to the trial import list.

Add this method directly above `_handle_trial_started`:

```python
    def _complete_trial(self, sub, data, *, charged):
        """Turn a trial into an active subscription once money has moved.

        Called from every event that can carry the first real charge, so the order
        Dodo delivers them in does not matter. Returns True only on the transition,
        which is the one moment the first-payment side effects run.
        """
        if not charged or sub.status != Subscription.Status.TRIALING:
            return False
        sub.status = Subscription.Status.ACTIVE
        sub.save(update_fields=["status"])
        try:
            from apps.referrals.services import on_referee_first_payment

            on_referee_first_payment(sub.email)
        except Exception:
            logger.exception("referrals: on_referee_first_payment failed for %s", sub.email)
        try:
            self._record_partner_commission(sub.email, data)
        except Exception:
            logger.exception("partners: record_commission failed for %s", sub.email)
        logger.info("Trial converted to a paid subscription for %s", sub.email)
        return True
```

In `_handle_subscription_renewed`, directly after `if not sub: return`, insert:

```python
        first_charge = self._complete_trial(sub, data, charged=True)
```

and change the renewal email call from `self._queue_billing_emails(sub, is_renewal=True)` to:

```python
            self._queue_billing_emails(sub, is_renewal=not first_charge)
```

Replace the body of `_handle_payment_succeeded` after the docstring with:

```python
        email = self._extract_email(data)
        if not email:
            return

        amount = payment_amount(data)
        if amount == 0:
            # A zero-amount payment is a trial start: nothing was charged.
            return

        sub = None
        try:
            sub = Subscription.objects.get(email=email)
        except Subscription.DoesNotExist:
            pass

        if sub and sub.status == Subscription.Status.TRIALING and not amount:
            # No proof that money moved. Recording this payment would mark the
            # trial as already charged, so wait for the confirmed charge.
            return

        if sub:
            self._store_latest_payment_id(data, sub)
            self._save_invoice_record(data, sub)

        if sub and sub.status == Subscription.Status.TRIALING:
            self._complete_trial(sub, data, charged=True)
            return

        if sub and sub.status != "active":
            sub.status = "active"
            sub.save(update_fields=["status"])
            logger.info("Payment succeeded, subscription activated for %s", email)
```

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -X utf8 manage.py test apps.accounts.tests_trial apps.accounts.tests_payments --settings=config.settings.test --noinput`
Expected: `OK`.

- [ ] **Step 5: Commit**

```bash
git add apps/accounts/views.py apps/accounts/tests_trial.py
git commit -m "feat(billing): run first-payment effects once when a trial converts"
```

---

### Task 5: Status API

**Files:**
- Modify: `apps/accounts/views.py` (`SubscriptionStatusView.get`, line ~325)
- Modify: `apps/accounts/tests_trial.py`

**Interfaces:**
- Consumes: `trial.trial_days_for(email)`.
- Produces: every status response gains `trial_days: int` (0 when no trial is offered to this account) and `trial_ends_at: str | None` (ISO 8601 UTC while `trialing`).

- [ ] **Step 1: Write the failing tests**

Append to `apps/accounts/tests_trial.py`:

```python
class TrialStatusTests(TestCase):
    def setUp(self):
        self.url = reverse("accounts:subscription-status")

    def _status(self, email, trial_days="7"):
        with mock.patch.dict(os.environ, {"TRIAL_PERIOD_DAYS": trial_days}):
            return self.client.get(self.url, {"email": email}).json()

    def test_new_account_is_offered_the_trial(self):
        body = self._status(BUYER)
        self.assertEqual(body["trial_days"], 7)
        self.assertIsNone(body["trial_ends_at"])

    def test_switch_off_offers_nothing(self):
        self.assertEqual(self._status(BUYER, trial_days="")["trial_days"], 0)

    def test_trialing_account_shows_when_the_trial_ends(self):
        Subscription.objects.create(
            email=BUYER,
            status="trialing",
            payment_subscription_id="sub_1",
            current_period_end=trial.period_end({"next_billing_date": "2026-12-25T00:00:00Z"}),
        )
        body = self._status(BUYER)
        self.assertEqual(body["trial_days"], 0)
        self.assertTrue(body["trial_ends_at"].startswith("2026-12-25"))

    def test_active_account_has_no_trial_end(self):
        Subscription.objects.create(email=BUYER, status="active", payment_subscription_id="sub_1")
        self.assertIsNone(self._status(BUYER)["trial_ends_at"])

    def test_internal_account_is_never_offered_a_trial(self):
        self.assertEqual(self._status(INTERNAL)["trial_days"], 0)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `python -X utf8 manage.py test apps.accounts.tests_trial.TrialStatusTests --settings=config.settings.test --noinput`
Expected: FAIL, `KeyError: 'trial_days'`.

- [ ] **Step 3: Implement**

Add a module-level helper in `apps/accounts/views.py`, directly above `class SubscriptionStatusView`:

```python
def _trial_status_fields(email, sub=None):
    """Trial fields shared by every branch of the subscription status response."""
    trial_ends_at = None
    if sub and sub.status == Subscription.Status.TRIALING and sub.current_period_end:
        trial_ends_at = sub.current_period_end.isoformat()
    return {"trial_days": trial_days_for(email), "trial_ends_at": trial_ends_at}
```

In `SubscriptionStatusView.get`, add `**_trial_status_fields(email),` as the last key of the internal-email response dict, `**_trial_status_fields(email, sub),` as the last key of the existing-subscription response dict, and `**_trial_status_fields(email),` as the last key of the no-subscription response dict (each directly after `"invoice_available": ...,`).

- [ ] **Step 4: Run the tests to verify they pass**

Run: `python -X utf8 manage.py test apps.accounts.tests_trial apps.accounts.tests_payments --settings=config.settings.test --noinput`
Expected: `OK`.

- [ ] **Step 5: Commit**

```bash
git add apps/accounts/views.py apps/accounts/tests_trial.py
git commit -m "feat(billing): report trial offer and trial end on the status API"
```

---

### Task 6: Rollout runbook, spec fix and full check

**Files:**
- Create: `docs/runbooks/free-trial-rollout.md`
- Modify: `docs/superpowers/specs/2026-12-18-seven-day-free-trial-design.md` (section 7)

- [ ] **Step 1: Fix the spec to match the built API**

In section 7 of the spec, replace the sentence that lists `trial_eligible` (boolean) with: "`SubscriptionStatusView` gains `trial_days` (integer, 0 when no trial is offered to this account) and `trial_ends_at` (ISO 8601 UTC, null unless the status is `trialing`)."

- [ ] **Step 2: Write the runbook**

Create `docs/runbooks/free-trial-rollout.md`:

```markdown
# Free trial rollout

Trials are off until `TRIAL_PERIOD_DAYS` is set on the production backend.

## Verify in Dodo test mode first

1. Point a test environment at Dodo test mode (`DODO_LIVE_MODE=false`, test key, test product ids).
2. Set `TRIAL_PERIOD_DAYS=7` there and restart.
3. Start a checkout as a new email and complete it with a Dodo test card.
4. Record which webhook events arrive and their payloads: at trial start, and at the first charge after the trial.
5. Check the subscription row: status `trialing`, `current_period_end` is the trial end, no invoice, no emails, no credits.
6. Advance or trigger the first charge and check: status `active`, first-payment emails sent once, partner commission and referral reward created once.
7. Cancel a second trial before it ends and check that no charge is attempted.

## If the events differ

The code assumes the first charge arrives as `subscription.renewed` or as `payment.succeeded` with a non-zero `total_amount` or `amount`.
It assumes the trial start arrives as `subscription.active` with `metadata.trial == "1"` and no charge.
If Dodo uses other events or field names, adjust `DodoWebhookView` and `apps/accounts/trial.py` and repeat the test run.

## Go live

1. Add `TRIAL_PERIOD_DAYS=7` to the production service in Coolify.
2. Restart the backend.
3. Run one real checkout with an internal test account that has no billing ids, and cancel it before day 8.

## Turn off

Remove `TRIAL_PERIOD_DAYS` and restart.
Existing trials keep running and convert normally.
```

- [ ] **Step 3: Run the full checks**

Run:

```bash
python -X utf8 manage.py test apps.accounts.tests_trial apps.accounts.tests_payments apps.accounts.tests --settings=config.settings.test --noinput
/c/Users/mrido/Optiminastic/ranking/ranking-be/venv/Scripts/ruff.exe check apps/accounts
/c/Users/mrido/Optiminastic/ranking/ranking-be/venv/Scripts/ruff.exe format --check apps/accounts/trial.py apps/accounts/tests_trial.py
python -X utf8 manage.py makemigrations --check --dry-run --settings=config.settings.test
```

Expected: tests `OK`, ruff clean, `No changes detected`.

- [ ] **Step 4: Commit**

```bash
git add docs/runbooks/free-trial-rollout.md docs/superpowers/specs/2026-12-18-seven-day-free-trial-design.md docs/superpowers/plans/2026-12-18-seven-day-free-trial-backend.md
git commit -m "docs: free trial rollout runbook and backend plan"
```

---

## Self-review notes

- Spec section 1 (switch) and 2 (eligibility): Task 1.
- Section 3 (checkout): Task 2.
- Section 4 (trial start): Task 3.
- Section 5 (first charge): Task 4.
- Section 6 (failures): no code change, the existing `on_hold`, `failed` and `cancelled` handlers apply, covered by the runbook's cancel check.
- Section 7 (status API): Task 5, with the spec corrected in Task 6.
- Section 8 (frontend): separate plan in the frontend repo.
- Rollout and tests: Task 6 runbook and the test classes in `apps/accounts/tests_trial.py`.
- Known limit: if `payment.succeeded` arrives before `subscription.renewed`, the confirmation email uses the renewal wording, because the later event sees an already active subscription.
