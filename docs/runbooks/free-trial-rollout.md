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

The code assumes the first charge arrives as `subscription.renewed`, or as `payment.succeeded` with a non-zero `total_amount` or `amount`.
It assumes the trial start arrives as `subscription.active` with `metadata.trial == "1"` and no charge.
A `payment.succeeded` with a zero or missing amount on a trialing subscription is ignored on purpose.
If Dodo uses other events or field names, adjust `DodoWebhookView` and `apps/accounts/trial.py` and repeat the test run.

## Go live

1. Add `TRIAL_PERIOD_DAYS=7` to the production service in Coolify.
2. Restart the backend.
3. Run one real checkout with an account that has no billing ids, and cancel it before day 8.

## Turn off

Remove `TRIAL_PERIOD_DAYS` and restart.
Existing trials keep running and convert normally.
