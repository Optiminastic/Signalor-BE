# Spec: Signals - conversions: add to cart, checkout, purchase (Epic Signals, Feature 6)

**Created**: 2026-11-30
**Status**: approved (user asked to proceed, 2026-11-30)
**Author**: Arkit Karmokar
**Epic**: signals

---

## Problem

The tracker counts visits per action, but Orders and Revenue read "-".
Brands judge work by sales, so the chain has to end in orders and money.

## Goal

The tracker records add to cart, checkout and purchase.
Each one is attached to its visit, so to the action or AI engine that sent the visitor.
The Outcomes tab's Orders and Revenue fill per action and in total.

## Requirements

### Must have

- **Script:** reads the store's existing GA4 ecommerce events from `window.dataLayer`.
  - Events pushed before the script loaded are read too.
  - Later pushes are caught by wrapping `push`.
  - Both `dataLayer.push({event: 'purchase', ecommerce: {...}})` and gtag's `['event', 'purchase', {...}]` work.
  - Mapping: `add_to_cart` → cart, `begin_checkout` → checkout, `purchase` → purchase.
  - `window.signalor.track(name, {value, currency, order_id})` covers stores without GA4 ecommerce.
  - Nothing is sent under Do Not Track or Global Privacy Control.
- **Payload:** a new event type `conversion` with:
  - `name`: cart, checkout or purchase;
  - `value`: 0 to 1,000,000;
  - `currency`: three letters;
  - `order`: an order id, 64 characters at most;
  - `pv`: the pageview it happened on.

  Anything else is refused.
- **Storage:** `TrackedConversion` holds the visit, kind, value, currency, order hash and time.
  - **The order id is never stored,** only `sha256(site, order_id)`.
  - A purchase with an order hash the site already has is skipped (unique per site).
- **Currency:** `TrackerSite.currency` is the reporting currency (default GBP).
  - Revenue sums only conversions in that currency.
  - Other currencies still count as orders.
  - No exchange rates are guessed.
- **Ledger:** backlink actions get `carts`, `orders` and `revenue` from conversions in the visits credited to them.
  - Actions with orders read Direct, and the reason names the orders and revenue.
  - Revenue stays labelled "reported".
- **Rollups:** `TrackedDaily` also keeps carts, checkouts, orders and revenue, so they outlive the 90-day raw retention.

### Out of scope

- Order webhooks for verified revenue (a later feature).
- Refunds.
- Per-item data.
- Exchange-rate conversion.

## Data model

Migration `0002`, additive only:
- the `TrackedConversion` table;
- `TrackerSite.currency`;
- four new columns on `TrackedDaily`.

## API changes

- The collect payload accepts `type: "conversion"`.
- The ledger's `traffic.carts`, `traffic.orders` and `traffic.revenue` are filled for backlink actions once the tracker sends data.

## Edge cases

- **A thank-you page reloaded:** same order id, counted once.
- **A conversion with no known pageview** (the script loaded late): attached to the visitor's open visit, or skipped if there is none.
- **A purchase without an order id:** counted, but it can't be deduped (stated in the help text).
- **A value as a string** ("49.99"): accepted if numeric. A negative, huge or non-numeric value is refused.
- **Another currency than the site's:** counted as an order, not added to revenue.
- **A faked purchase** sent from outside the page: it passes origin checks only when spoofed, and is capped by rate limits. This is why revenue is "reported".

## Testing criteria

- **Script (Node tests):**
  - a dataLayer purchase that already happened;
  - a later push;
  - the gtag format;
  - `signalor.track`;
  - add to cart and begin checkout;
  - nothing sent under Do Not Track.
- **Ingest:**
  - stored with the visit;
  - a duplicate order skipped;
  - the order id never stored;
  - a bad value or currency refused;
  - another currency excluded from revenue.
- **Ledger:** orders and revenue per backlink action; Direct when orders > 0.
- **Rollup:** conversions in the daily totals.

## Shopping dashboard (decided 2026-11-30: "Both")

Commerce numbers live in **Shopping**, as a "Sales from AI & backlinks" section above the Shopify readiness report.
It works without Shopify, on any store with the tracker.
**Outcomes keeps** its per-action Orders and Revenue columns.

- `GET /api/signals/runs/s/<slug>/sales/?days=30` (scoped, rate limited) returns:
  - `currency`;
  - `totals`: visits, carts, checkouts, orders, revenue, and the conversion rate (orders / visits);
  - `funnel`: visits → cart → checkout → order;
  - `by_source`: AI engines, each backlink site, search, other referral and direct, each with visits, orders and revenue;
  - `top_actions`: the five backlink actions with the most revenue.

  It returns `null` totals when no tracker is sending, never zeros.
- **Frontend:** the Shopping page shows the section, reusing the tick-meter funnel and table styles. Until the tracker reports in, it shows the tracker setup card instead.

### Update (2026-11-30): everything shopping-related in Shopping

User decision: "keep everything related to shopping in the shopping; create insights in shopping and put it there".
This supersedes "Outcomes keeps its per-action Orders and Revenue columns".

- **Shopping gets two views:**
  - **Insights** (new, first): totals, funnel, sales by source, and sales by action.
  - **Readiness**: the existing Shopify product scoring.
- **Signals → Outcomes shows actions, stages, citations and visits only.** Add to cart, orders and revenue are removed from its strip, journey card, rows, backlinks table and drawer.
  The ledger API still returns them (harmless), but the dashboard reads commerce only through `/sales/`.
