# Agency brand quota design

## Problem

A single Agency subscription at 69.99 GBP a month unlocks up to 5 brands.
The brand limit is a flat per-plan constant, not what the customer paid for.
An agency that needs 2 brands should pay for 2 brands.

## Decision

One Dodo subscription per agency, with quantity equal to the number of brands.
Price is 69.99 GBP per brand, so 2 brands cost 139.98 GBP a month.
The brand limit for an agency on the `agency` plan is the paid quantity, stored as `Subscription.brand_quota`.

## Scope of slice 1 (this change)

- Add `Subscription.brand_quota` (default 1) and a migration.
- Agency checkout accepts `brands` (1 to `MAX_BRANDS_PER_CHECKOUT`) and sends it to Dodo as the cart quantity.
- The webhook and the checkout verifier set `brand_quota` from Dodo's quantity, falling back to the `brands` value in checkout metadata.
- `plan_max_projects` returns `brand_quota` for the `agency` plan.
- The status API returns `brand_limit` and `brands_used`.

## Out of scope for slice 1

- The brands stepper on the pricing page (slice 2).
- Raising the quantity on an existing subscription (slice 3).

## Existing agencies

Every existing subscription gets `brand_quota = 1` from the migration default.
Agencies that had up to 5 brands can no longer add brands until they buy more.
Brands they already created are not deleted.
Retired `pro` and `business` plans keep their current allowance and are not affected.
Staff can still grant a specific customer more with the brand limit override.

## Brand accounts

Individual accounts stay at exactly 1 brand, regardless of plan.
All three brand creation paths already call `project_limit_reached` under the same advisory lock.

## Trial interaction

The 7 day trial applies to the whole order, so 2 brands are free for 7 days and then cost 139.98 GBP.

## Risks

- Dodo's quantity fields are unverified because there is no test environment.
- The first real agency purchase is the test.
- The metadata fallback keeps the quota correct even if Dodo omits quantity from a payload.
