# Spec: Shopping - product page audit (any site, built for Next.js)

**Created**: 2026-11-30
**Status**: approved (user: "build it for signalor", 2026-11-30)
**Author**: Arkit Karmokar

---

## Problem

Shopping's only product analysis ("Readiness") scores products pulled from Shopify's API.
Brands connect Next.js sites, so they get no product analysis at all.
Per the focus decision (Signalor and the GitHub App, no Shopify), the dashboard should not show Shopify there.

## Goal

**Shopping → Product pages** audits a store's real product pages, the way AI shopping assistants and Google's merchant listings read them.
- **For each product:** a score with the exact issues and how to fix them.
- **Across the catalog:** how many products are ready, the top issues with counts, and duplicate descriptions.

## Requirements

### Must have

- **Discovery:**
  - the site's sitemap (product sitemaps included) through the existing SSRF-guarded crawler;
  - URLs matching product patterns (`/products/`, `/product/`, `/p/`, `/item/`, `/shop/<x>`).

  If none match, the first 30 sitemap URLs are fetched and only pages declaring a `Product` are kept. At most 50 products per audit.
- **Parsing:**
  - **`Product` JSON-LD** (including `@graph`, `@type` lists, offer lists and `AggregateOffer`): name, image, description, brand, sku / gtin, offers (price or lowPrice, currency, availability), rating, reviews, shipping details, return policy.
  - **The page's HTML:** title, H1, meta description, canonical, noindex, image alt text, and the price shown on the page.
- **Scoring, 100 minus deductions:**

  | Issue | Deduction |
  |---|---|
  | No Product schema | 30 |
  | No price | 12 |
  | No availability | 8 |
  | No currency | 4 |
  | No image | 8 |
  | Images missing alt | 4 |
  | Thin description (< 200 characters) | 10 |
  | Description duplicated on another product | 6 |
  | No brand | 4 |
  | No SKU / GTIN | 4 |
  | No rating | 3 |
  | No shipping / returns | 3 |
  | Schema price not on the page | 4 |
  | No H1 | 2 |
  | No meta description | 2 |
  | No canonical | 2 |
  | Noindex | 10 |
  | AI crawlers blocked by robots.txt | 10 |

  The score is never below 0.
  **Ready** means a score ≥ 80 with schema, price and availability present.
- **Storage:**
  - `ProductAudit`: org, status, counts, average score, error, started / finished;
  - `ProductAuditPage`: url, title, score, price, currency, availability, issues, image count, description hash.
- **Endpoints** (scoped like every run endpoint):
  - `POST runs/s/<slug>/products/audit/` starts an audit in the background: 202, or 409 while one is running. Expensive throttle.
  - `GET runs/s/<slug>/products/` returns the latest audit: the summary, top issues with counts, duplicate groups and pages.
- **Frontend, Shopping tabs:** Insights · **Product pages**. The Shopify "Readiness" tab and its dashboard components are removed (the backend is unchanged, for the Shopify app).
  - **Product pages shows:**
    - an "Audit product pages" button with the last run time and a running state;
    - a summary strip (audited, ready, average score, missing Product schema);
    - a top-issues card (tick meters);
    - a product table (score, price, availability, issues);
    - a drawer per product with its checklist and how to fix each item.

### Out of scope

- AI shopping visibility (which products AI answers name): phase 2.
- "Fix with GitHub": phase 2.
- Microdata or RDFa Product markup: JSON-LD only, as Next.js sites use.
- Rendering JavaScript-only pages.

## Edge cases

- **No sitemap, or no product pages found:** the audit finishes with 0 products and says why.
- **A page fails to load:** it's skipped and counted.
- **Invalid JSON-LD:** that script is ignored.
- **A price written as text** ("£49.99"): it's normalised before comparing.
- **A second audit started while one runs:** 409.
- **Another brand's slug:** 404.

## Testing criteria

- Discovery patterns.
- JSON-LD parsing: `@graph`, `@type` lists, offer lists and `AggregateOffer`.
- Scoring deductions and the ready rule.
- Duplicate descriptions.
- Price on the page.
- The run with the fetch mocked (no network), plus failures.
- Endpoints: start, 409, scoping, the latest result.
- Frontend render tests.
