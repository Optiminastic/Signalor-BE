# Spec: Plan - crawler-based AI pickup forecast

**Created**: 2026-11-30
**Status**: approved (user: "ya", 2026-11-30)
**Author**: Arkit Karmokar
**Epic**: signals / plan

---

## Problem

The Plan tab forecasts each deliverable's impact window as **live + 14 to 21 days of "AI pickup"**.
That pickup figure is a fixed guess, the same for every brand and every page.
A brand that ChatGPT's search bot visits daily and a brand no AI crawler has touched in a month get the same forecast.
The user asked for "crawler analysis of how much time it will take to get the citations" (2026-11-30).

## Goal

Replace the fixed 14 to 21 days with a **per-brand measured pickup time**, built from data we already collect:
- **how soon AI crawlers reach a page after it goes live** (from `CrawlerHit`);
- **how soon AI answers cite a page after it's crawled** (from `PromptCitation` plus `PromptResult.checked_at`).

Every forecast shows its evidence and falls back to the labelled 14 to 21 day estimate until there's enough data.

## User stories

- As an agency, I want impact dates based on how AI engines actually treat this client, so the roadmap is credible.
- As a brand owner, I want to see when AI crawlers last visited my pages and how fast citations follow, so I know what to expect.
- As an agency, I want the forecast to say when it's still a guess, so I don't over-promise.

## Data (all already stored; no new collection)

- **`CrawlerHit`** (org, bot, path, hit_at): from the Crawlers tab (log ingest) and the Next.js server tracker.
  Bots group into **answer engines** (oai-searchbot, chatgpt-user, perplexitybot, perplexity-user, claude-user, claude-searchbot), which fetch to answer now, and **training crawlers** (everything else in `crawler_bots.AI_CRAWLERS`).
- **`PromptCitation`** (url, is_brand), with `PromptResult` (engine, checked_at): the brand's pages cited in tracked prompts, and when.
- **Signals action ledger** (`live_at`, target path): when a page change went live, which gives "live → first crawl" samples.

## Measurements (deterministic; no AI), last 90 days per brand

1. **Recrawl interval per bot group:** the median days between consecutive hits on the same path.
2. **Live → first AI crawl:** for ledger actions with a target path, the days from `live_at` to the first answer-engine hit on that path, and separately for training crawlers.
3. **Crawl → first citation:** for each brand URL first cited in the window, the days from the most recent answer-engine hit on its path before that citation, to the citation's `checked_at`.
4. **Pickup forecast in days:** `crawl_wait + citation_lag`, where:
   - `crawl_wait` = the median of (2), or half of (1) when (2) has fewer than 5 samples;
   - `citation_lag` = the median of (3);
   - the window runs from the medians to the 75th percentiles.
5. **Confidence:**
   - `measured` when both parts have at least 5 samples;
   - `partial` when only the crawl part does (citation lag falls back to 7 days, labelled);
   - `estimate` otherwise (falls back to the current 14 to 21).

## Requirements

### Must have

- **Endpoint** `GET runs/s/<slug>/pickup/`, scoped like every run endpoint and polling-throttled, returns:
  - `forecast {min_days, max_days, confidence}`;
  - `parts {crawl_wait, citation_lag}`, each with median, p75, samples and source;
  - `bots`: per bot group, its recrawl interval, last hit and hits in 30 days;
  - optional `?paths=/a,/b` (up to 20) for per-page last crawl per group, and the per-page forecast when that page has its own samples.
- **Computed on request from indexed queries,** cached for 1 hour per brand (keyed by org and paths).
- **Frontend, Plan tab:**
  - **The forecast maths takes the pickup window from the endpoint** in place of the constant `PICKUP_LAG`. `estimate` keeps 14 to 21 exactly as today.
  - **Smart Forecast** gets a pickup card showing "AI pickup: ~9 to 13 days · measured from 41 crawls and 12 citations", or "estimate: not enough crawler data yet".
  - **The deliverable drawer's formula** shows the measured parts (`L_pickup = crawl wait 4d + citation lag 5d`), plus last crawl per bot group for the deliverable's page when it has one.
  - **"Simulate lag" still only changes client lag.** Pickup is measured, not simulated.
- **No crawler telemetry for a brand** (no `CrawlerHit` rows): confidence is `estimate`, with "Connect crawler logs or the Next.js tracker to measure this".

### Nice to have

- A per-engine split (ChatGPT vs Perplexity vs Google) once there are enough samples.
- A trend: the pickup forecast this month against last month.

### Out of scope

- A Plan persistence API (deliverables are still sample data; per-page forecasts apply once deliverables carry a page path).
- Guaranteeing citations: a crawl doesn't guarantee one, so the UI shows a window and its evidence, never a promise.
- New crawler collection (uses only what the Crawlers tab and tracker already store).

## Edge cases

- **Only training-crawler hits, no answer-engine hits:** crawl wait comes from training recrawls, labelled "training crawlers only; citations may take longer".
- **Citations with no prior crawl on that path** (cited from cache or an off-site copy): excluded from the citation lag samples, and counted separately.
- **A page that's never crawled:** its per-page forecast says "not crawled yet", and the brand-level forecast still applies.
- **Outliers:** medians and p75 are used, never means. Samples over 120 days are dropped.
- **Clock skew between log sources:** hits are stamped server-side at ingest; times are used as stored.
- **Another brand's slug:** 404.

## Testing criteria

- Pure functions:
  - recrawl intervals;
  - the live → first crawl and crawl → citation pairing;
  - medians and p75;
  - the confidence rules and fallbacks;
  - the bot grouping.
- Endpoint: scoping, the no-telemetry estimate, partial, measured, path filtering, the cache.
- Frontend: the forecast uses the endpoint window, `estimate` stays at 14 to 21, the pickup card and drawer formula render each confidence state.

## Dependencies

- `CrawlerHit` data for the brand (Crawlers tab ingest or the Next.js tracker).
- Prompt tracking with citations.
- The signals action ledger (for live → first crawl samples).
