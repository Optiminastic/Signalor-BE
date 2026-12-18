# Seven-day free trial

Date: 2026-12-18
Status: backend built, frontend pending

## Goal

A first-time subscriber starts a paid plan with 7 free days.
Their card is collected at checkout and charged automatically on day 8.
If they cancel before then, they are never charged.

## Scope

- Plans: Self-Serve Brand (`starter`) and Agency per-brand (`agency`).
- Eligible: an account with no Dodo subscription id and no Dodo customer id on its `Subscription` row.
- Not eligible: anyone who has ever started a Dodo checkout that created a subscription, including past trials.
- Out of scope: trial length per plan, a "trial started" email, card-fingerprint abuse prevention.

## Background

- `POST /api/payments/create-checkout/` builds a Dodo checkout session in `CreateCheckoutSessionView`.
- The Dodo SDK (1.94.0) accepts `subscription_data={"trial_period_days": N}` on `checkout_sessions.create`.
- `Subscription.Status.TRIALING` and `Subscription.is_active` (active or trialing) already exist.
- The `subscription.active` webhook currently treats the first event as a paid purchase.
  It sets status `active`, saves an invoice record, grants plan credits, sends the billing emails, runs the referee referral hook and records the partner commission.
- Plan credits only pay for marketplace orders, so they do not gate trial access.

## Design

### 1. Switch

- New setting `TRIAL_PERIOD_DAYS`, read from the environment, default `0`.
- `0` means trials are off and every code path behaves exactly as today.
- A positive value turns trials on for eligible accounts.

### 2. Eligibility

- New function `is_trial_eligible(email)` in `apps/accounts/subscription_utils.py`.
- It returns true only when there is no `Subscription` row for the email, or the row has empty `payment_subscription_id` and empty `payment_customer_id`.
- The email comes from the verified identity, never from the request body.
- Internal emails are never offered a trial, they already have free access.

### 3. Checkout

- When `TRIAL_PERIOD_DAYS > 0` and the account is eligible, `CreateCheckoutSessionView` adds `subscription_data={"trial_period_days": TRIAL_PERIOD_DAYS}`.
- It also adds `"trial": "1"` to the checkout metadata, so the webhook can tell a trial start from a paid start.
- The create-checkout response gains `trial_days` (0 when no trial).

### 4. Trial start (`subscription.active`)

- When the metadata carries `trial: "1"`, the handler sets `status = "trialing"`.
- `current_period_end` is the trial end, taken from `next_billing_date`.
- The handler still saves the subscription id, customer id and plan.
- The handler skips the paid-purchase side effects: invoice record, plan credits, billing emails, referee referral hook and partner commission.
- Access is unchanged, because `trialing` already counts as active.

### 5. First real charge (day 8)

- `subscription.renewed` and `payment.succeeded` move a `trialing` subscription to `active`.
- On that transition, and only then, the first-payment side effects run once: billing emails, plan credits, referee referral hook and partner commission.
- Each of those is already idempotent on the payment id, so a replayed webhook does nothing twice.
- The transition is detected by the previous status being `trialing`, read before it is overwritten.

### 6. Failures

- A failed card on day 8 goes through the existing `subscription.on_hold` and `subscription.failed` handlers.
- Cancelling during the trial goes through the existing `subscription.cancelled` handler.

### 7. Subscription status API

- `SubscriptionStatusView` gains `trial_days` (integer, 0 when no trial is offered to this account) and `trial_ends_at` (ISO 8601 UTC, null unless the status is `trialing`).
- The frontend uses these to choose button text and to show the end date.

### 8. Frontend

- When trials are on, the plan button reads "Start 7-day free trial" instead of "Subscribe now".
- Text under the button: "Then {price}/month. Cancel anytime before day 8."
- The billing page shows "Trial ends {date}" while status is `trialing`.
- The launch-step paywall copy follows the same wording.
- A signed-out visitor sees the trial wording, and the backend decides eligibility at checkout.

## Rollout

1. Merge with `TRIAL_PERIOD_DAYS` unset, so nothing changes for customers.
2. In Dodo test mode, run a trial checkout and record which webhook events arrive at trial start and at the first charge.
3. If the events differ from section 4 and 5, adjust the handlers and repeat.
4. Set `TRIAL_PERIOD_DAYS=7` in Coolify and restart the backend.

## Tests

- Eligibility: new account, account with an unpaid row, account with a Dodo subscription id, internal email.
- Checkout: trial payload and metadata when on and eligible, no trial payload when off, ineligible, or internal.
- Webhook trial start: status `trialing`, no invoice, no credits, no emails, no commission.
- Webhook first charge: `trialing` to `active`, side effects run once, replay does nothing.
- Regression: a non-trial `subscription.active` behaves exactly as before.

## Known limits

- A person can start another trial with a different email address.
- The exact Dodo events at trial start and first charge are unverified until the test-mode run in the rollout.
