# Spec: Shopping - Google Shopping listings (DataForSEO Merchant API)

**Created**: 2026-11-30
**Status**: approved (user: "ya", 2026-11-30): $5/day cap, 20 products per brand, other sellers included
**Author**: Arkit Karmokar
**Epic**: signals (Shopping)

---

## Problem

Product pages tells a brand whether AI assistants can *read* its products.
It doesn't say whether those products actually *show up* where shoppers and AI shopping answers look: Google Shopping.
It also doesn't say at what price, or how the price compares with other shops selling the same product.
Google Shopping data is one of the main sources AI shopping answers draw on.

## Goal

For each product found by the product page audit, Shopping → Product pages also shows:
- **Listed in Google Shopping:** yes or no, its position, and the price Google shows;
- **Other sellers of the same product:** their total price (including shipping), and whether you're the cheapest;
- **Price mismatch:** Google showing a different price from your page, which is a Merchant Center disapproval risk;
- the Google rating and review count;
- a summary: "12 of 20 products appear in Google Shopping · 3 are undercut by another seller".

## User stories

- As a store owner, I want to know which of my products don't appear in Google Shopping, so I can fix my product feed.
- As a store owner, I want to see who else sells my product and for how much, so I can price competitively.
- As an agency, I want a weekly picture of Google Shopping coverage across a client's catalog.

## Data source (docs read and sandbox checked, 2026-11-30)

- **Two steps only, no instant mode.** You submit a task, then collect the result later. Collecting is free; you pay per submitted task. Results are kept for 30 days.
- **Step 1, Products search:**
  - `POST /v3/merchant/google/products/task_post` with `keyword`, `location_code`, `language_code`, `tag`;
  - then `GET /v3/merchant/google/products/task_get/advanced/<id>`.
  - Each `google_shopping_serp` item has `title`, `domain`, `seller`, `price`, `old_price`, `currency`, `rank_group`, `shopping_url`, `product_id`, `data_docid`, `gid`, `product_rating`, `reviews_count`, `delivery_info` and `stores_count_info`.
  - Billed per page of up to 40 results.
- **Step 2, Sellers of one product:**
  - `POST /v3/merchant/google/sellers/task_post` with `product_id`, `data_docid` and `gid` (from step 1);
  - then `task_get/advanced/<id>`.
  - Each seller has `seller_name`, `domain`, `base_price`, `shipping_price`, `total_price`, `currency`, `rating` and `product_availability`.
  - Billed per page of up to 10 sellers.
- **Location codes:** the same as AI mentions (UK 2826 checked in the sandbox). The market setting is shared with AI mentions.
- **Price:** the pricing page wasn't readable, so the cost per task is **unconfirmed** and must be checked before release.
- **Not used:** Product Info, Reviews (the Reviews spec is next) and Sellers Ad URL.

## Requirements

### Must have

- **Which products get checked:** products from the brand's latest finished product audit that have a product name, best score first, **up to 20** (a setting).
- **The search term** is the product name from its Product schema. If the name is shorter than 3 words, the brand name is added in front.
- **How a listing is recognised as yours:** the result's `domain` is the brand's domain or a subdomain of it, or `seller` matches the brand name. The best-ranked match wins.
- **Running it:**
  - "Check Google Shopping" submits one step-1 task per product, tagged with the listing id.
  - A poller (`run_shopping_checks`, every 10 minutes) collects finished tasks.
  - For each product found as yours, it submits one step-2 task, then collects that too.
  - Tasks not ready within 24 hours are marked expired.
  - The poller never makes paid calls inside a database transaction.
- **Stored per product:**
  - found (yes or no), position;
  - Google's price and currency, and whether it differs from the page's price by more than 1%;
  - rating and review count, the Google Shopping link;
  - up to 10 other sellers (name, domain, total price, shipping, availability);
  - the cheapest other price, and whether you're the cheapest;
  - up to 5 competing listings from the search (title, seller, price), shown for products not found.
- **Spend:**
  - a manual check at most once a day per brand;
  - a weekly scheduled check;
  - its own daily cap, `SHOPPING_CHECKS_DAILY_BUDGET_USD`, checked before submitting;
  - each task's real `cost` stored;
  - no automatic resubmits (each one is billed).
- **Endpoints**, scoped like every run endpoint:
  - `POST runs/s/<slug>/products/google-shopping/`: 202, 409 while running, 429 if too soon or over budget, 503 if DataForSEO isn't configured, 400 if there's no product audit yet.
  - `GET runs/s/<slug>/products/` gains a `google_shopping` block: status, checked or found counts, and per-page listing data.
- **Frontend, Product pages:**
  - a "Check Google Shopping" button next to the audit button;
  - a summary cell "In Google Shopping";
  - two table columns: Google Shopping ("#3 · £89.00", "Not found", "Checking…") and "Cheapest other";
  - a drawer section listing your listing, the other sellers by total price, a price-mismatch warning, and the competing listings when the product isn't found.
  - **Brands with no products found** see none of this.

### Nice to have

- A price mismatch becomes a Product pages issue ("Google shows a different price").
- "Not found in Google Shopping" links to Google Merchant Center setup help.

### Out of scope

- Connecting the brand's own Merchant Center account (a separate, OAuth-based integration).
- Product reviews and seller reviews (next spec).
- Ads and sponsored listings: organic `google_shopping_serp` results only.
- Amazon.

## Edge cases

- **No finished product audit:** 400, "Audit your product pages first".
- **A product name that's too generic** ("T-shirt"): the brand name is added, and the match still needs the brand's domain or seller name.
- **The brand sells through marketplaces only** (Amazon, eBay): the product is not found as theirs. The competing listings still show, including the marketplace.
- **Different currencies:** prices are only compared when the currencies match. Otherwise they're shown without a comparison.
- **A step-1 task fails or expires:** that product shows "Couldn't check" and the rest carry on.
- **The worker restarts mid-check:** pending tasks are recorded in the database, so the poller resumes. Nothing is resubmitted.
- **The budget is reached mid-submit:** remaining products are marked "skipped (budget)".
- **Another brand's slug:** 404.

## Testing criteria

- Matching (domain, subdomain, seller name), the search term rule, the price mismatch and cheapest-seller maths, and currency guarding, using the recorded sandbox payloads.
- The task lifecycle with the API mocked: submit, then not ready, then collected, then step 2; plus expiry, failure, restart (no resubmit) and the budget stop.
- Endpoints: scoping, 400, 409, 429, 503, and the products payload with the listing data.
- Frontend: render tests for the columns, the drawer section and the hidden state.

## Dependencies

- A finished product audit (Product pages).
- DataForSEO credentials with Merchant API access.
- Scheduler entries: `run_shopping_checks` every 10 minutes (the poller), plus a weekly check.

## Decisions (2026-11-30)

1. Daily cap `SHOPPING_CHECKS_DAILY_BUDGET_USD` = $5, separate from AI mentions.
2. `SHOPPING_CHECK_MAX_PRODUCTS` = 20, best-scoring first.
3. Step 2 (other sellers) included, only for products found as the brand's.
