# Epic: Signals

**Created**: 2026-11-27
**Status**: planning
**Owner**: Arkit Karmokar

---

## Why

Signalor takes many actions for a brand: backlinks and satellite articles, schema and technical fixes, content, outreach, and Plan deliverables the client carries out.
Today we can show that the work was done, but not what it caused.
Signals is an area inside Signalor that records every action and watches what happens after it, from crawl to citation to visit to purchase.
That lets a brand see which actions earn money.

---

## Success Criteria

- [ ] Every action from the listed sources appears in the Signals timeline, with where it happened (URL) and when, within an hour of happening.
- [ ] For any backlink Signalor created, the brand sees clicks, visits, add to cart, purchases and revenue that came through it.
- [ ] Each action shows its outcome at 7 / 14 / 30 / 90 days against a baseline, labelled **Direct**, **Likely** or **Mixed**.
- [ ] When a signal isn't installed or has no data, the result reads **unknown**, never zero.
- [ ] The Plan tab's Impact column and the Overview's AI traffic use measured outcomes instead of forecasts or GA4.

---

## Features

| # | Feature | Status | Spec | Plan | Depends On | Effort |
|---|---------|--------|------|------|------------|--------|
| 1 | Signals tab and action timeline (fake data) | building | - | - | - | M |
| 2 | Action ledger API (existing action sources) | building | - | - | #1 | M |
| 3 | Tagged links on everything Signalor creates | building | - | - | #2 | S |
| 4 | Owned tracker: script, ingest, visits and AI referrals | building | - | - | #3 | L |
| 5 | Tracker install: setup page and GitHub Agent PR | building | - | - | #4 | S |
| 6 | Conversions: add to cart, checkout, purchase | building | - | - | #4 | M |
| 7 | Signal adapters: per-URL time series | building | - | - | #2 | M |
| 8 | Outcome engine: windows and Direct / Likely / Mixed | building | - | - | #6, #7 | M |
| 9 | Outcome UI and rollups (Plan, Overview, weekly report) | todo | - | - | #8 | M |

---

## Feature Briefs

### Feature 1: Signals tab and action timeline (fake data)

A **Signals** entry in the dashboard sidebar with a timeline of actions.
Each action card shows what was done, where, when, by whom, and an outcome chain that fills in over time (crawled, indexed, cited, clicks, visits, orders, revenue).
Totals sit on top, for example "12 backlinks this month, 1,840 visits, 37 orders, £4,210".
Built on sample data behind a store seam, like the Plan tab, so it is visible first and the API swaps in later.

### Feature 2: Action ledger API (existing action sources)

One read model and endpoint that normalise the action sources that already exist into a single stream: what, target URL, when, actor, source, status.
Sources: Growth Agent `GrowthTask` / `GrowthAction` / `AgentActionLog`, auto-fix `GeoImprovement`, GitHub Agent PRs, `UserAction` linked to `Recommendation`, and Plan deliverables.
Each source gets a small adapter, so no existing model changes shape.
The timeline from Feature 1 switches from sample data to this endpoint.

### Feature 3: Tagged links on everything Signalor creates

Every link Signalor places carries UTMs and a signed placement id, starting with `sponsored_mention` in `satellite_channel.py`, then guest posts and social.
The placement id resolves back to its ledger action, so a click can be credited to the exact backlink that earned it.
The link keeps `rel="sponsored"`, and the tag never changes the article text.

### Feature 4: Owned tracker: script, ingest, visits and AI referrals

A small, cookieless first-party script on the brand's site, plus an ingest endpoint that reuses the signed per-org token pattern of the crawler ingest.
It records pageviews, landing pages, AI referrals (reusing the `engine-domains` classification), UTMs and placement ids, time on page and scroll depth.
Same-day journeys are stitched with a server-side hash that rotates daily, with nothing stored on the device; a first-party id for 30-day attribution only when the site's consent banner allows it.
Raw events are kept 90 days, with daily rollups for the dashboard.

### Feature 5: Tracker install: setup page and GitHub Agent PR

A setup card that shows the brand its script tag and confirms when the first event arrives, like the Crawler Logs setup.
For Next.js repos, the GitHub Agent opens one PR that adds both the tracker and the existing AI-crawler middleware.

### Feature 6: Conversions: add to cart, checkout, purchase

The tracker listens to the GA4 ecommerce events most stores already push to `dataLayer` (`add_to_cart`, `begin_checkout`, `purchase` with value and currency).
Stores without them call `signalor.track('purchase', { value, currency })`.
Each conversion is attached to its journey, and through it to the placement or AI engine that brought the visitor.

### Feature 7: Signal adapters: per-URL time series

Turns the signals Signalor already collects into daily series per URL and per brand: `CrawlerHit`, prompt tracking citations (`PromptPresence`), `RankObservation`, `BrandMention`, GSC clicks and queries, and the tracker's visits and conversions.
This is what the outcome engine reads; each series knows when it has no data, so missing data reads as unknown.
Prompt citations are kept per prompt and per engine (ChatGPT, Gemini, Claude, Perplexity), so an action's "Cited" stage can name the exact prompts that started citing its page.

### Prompt performance linked to actions (part of Features 7 and 9)

The Prompts tab already shows each tracked prompt's visibility, sentiment, mentions, and per-engine results over time.
Signals adds the missing link both ways:
- **Outcomes → action drawer:** "Cited for 2 prompts" lists those prompts with their before vs after per engine.
- **Prompts → prompt detail:** a "What moved this prompt" list of the actions that touched the cited page, each with its Direct / Likely / Mixed label.

(Requested 2026-11-27.)

### Feature 8: Outcome engine: windows and Direct / Likely / Mixed

For each action, compares a baseline before it with windows after it (7 / 14 / 30 / 90 days), using the Plan tab's lag model for when each signal should move.
Each result is labelled:
- **Direct**: a tagged click or journey links the action to the visit or purchase.
- **Likely**: the signal moved on the action's page after the expected lag, with no other action on that page in the window.
- **Mixed**: other actions touched the same page in the window, so credit is shared.

Runs on a schedule (Celery), stores results per action and window, and never reports a result without enough data.

### Feature 9: Outcome UI and rollups (Plan, Overview, weekly report)

The timeline's outcome chains and totals switch to real outcomes, with the label on every number.
A Backlink ROI view lists each backlink: clicks, visits, add to cart, orders, revenue.
Rollups feed the Plan tab's Impact column, the Overview's AI traffic KPI and the Growth Agent's weekly report.

---

## Risks

- **Consent (UK / EU).** Linking a click to a purchase days later needs consent. The no-consent mode is limited to same-day journeys. Have the approach reviewed before launch.
- **Brands must install the script.** Without it, the chain stops at clicks. Feature 5 and the GitHub Agent PR exist to make install easy; everything else must say unknown, not zero.
- **Ad blockers.** Some visitors' blockers will stop the script, so counts are a floor. Order webhooks (later) fill purchase gaps.
- **Event volume on a single production server.** Ingest must be cheap (batched writes, rollups, 90-day retention) to stay inside the 99.95% uptime target.
- **The tracker's ingest is public.** Its token sits in the brand's page source, so anyone can send events, including fake purchases.
  Per the backend rules:
  - check the event's origin against the brand's domain;
  - rate-limit per org and per IP;
  - stamp server time and validate every field;
  - dedupe on an event id.

  Browser-reported revenue is labelled **reported**; only order webhooks (later) make it **verified**.
- **Attribution honesty.** Overlapping actions on one page make causation unclear. The Direct / Likely / Mixed labels must be strict, or customers will stop trusting the numbers.
- **`dataLayer` differences.** Stores name ecommerce events differently; Feature 6 needs a mapping for common variants.
- **Search queries are not visible per person.** Only GSC page-level queries are available, and the satellite sites' GSC setup is still pending in production.

---

## Notes

- **Relation to the agent platform roadmap.** Signals delivers an early slice of `docs/implementation/IMPLEMENTATION_ROADMAP.md` Phase 10 (outcome measurement, baselines, attribution caveats).
  It follows `PRODUCT_REQUIREMENTS.md` §9: execution progress (stages), leading indicators (crawled, cited) and lagging business outcomes (visits, orders, revenue) stay separate, and no causation is claimed from correlation (the Direct / Likely / Mixed labels).
  - Feature 2 only reads Growth Agent data and changes nothing there.
  - Features 3 and 8 touch the agent platform (link insertion, outcome evaluation), so each needs explicit approval under its rules before it starts.
- **Reuse map (decided 2026-11-27).** Only MIT / BSD / Apache code may be copied, with its license notice; AGPL projects are studied, never copied.
  - Feature 3 (tagged links): Dub's click-id and conversion design (AGPL, design only).
  - Feature 4 (tracker): Umami's tracker and event tables (MIT, code reuse allowed); `navigator.sendBeacon` for events sent when the visitor leaves the page.
  - Feature 6 (conversions): GA4 ecommerce event names (`add_to_cart`, `begin_checkout`, `purchase`) plus Matomo's tracker ecommerce design (BSD-3).
  - Later replays: rrweb (MIT).
  - Rejected: running or forking PostHog (heavy, `ee/` proprietary), Snowplow's pipeline (Limited Use License), Matomo's server (GPL, PHP), Fathom and Simple Analytics (closed or abandoned).
  - The outcome engine (Feature 8) has no open-source equivalent and is Signalor's own code.
- **Out of scope for this epic:** session replay and heatmaps, Shopify and WordPress plugins (outside the current Signalor + GitHub App focus), and order webhooks (Stripe or Shopify), which are a follow-up for purchases the script misses.
- **Prerequisite for search queries on backlinks:** finish the satellite GSC setup in production (`SATELLITE_GSC_ORG_SLUG`, add the 5 domains to GSC, run `mark_satellite_links_sponsored`).
- **Operations for Feature 4 (before release):**
  - Schedule `python manage.py run_signals_rollup` hourly (cron or the scheduler service), to rebuild daily totals and expire raw visits after 90 days.
  - Production needs Redis as the cache (it already is), for rate limits, dedupe and the daily salt.
  - Schedule `python manage.py run_signals_outcomes` nightly (Feature 8: judges fixes and content).
- **Frontend first:** each feature should end in something visible in the dashboard. Feature 1 runs on sample data so the UI can be reviewed before the backend exists.
- **Already in place:** `CrawlerHit` plus the crawler ingest and Next.js middleware (AI bots), `crawler_access.py` (robots policy against real visits), and the Plan tab's lag model.
- **Backend:** `ranking-be` (Django).
  **Frontend:** the signalor dashboard (`feat/dashboard-redesign`).
