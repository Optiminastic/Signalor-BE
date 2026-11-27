# Spec: Signals - owned tracker: script, ingest, visits and AI referrals (Epic Signals, Feature 4)

**Created**: 2026-11-27
**Status**: draft (awaiting approval: public endpoint, new tables, privacy)
**Author**: Arkit Karmokar
**Epic**: signals

---

## Problem

The Outcomes tab can show what Signalor did, and now which AI engines cited it, but not who it sent to the brand's site.
GA4 data is thin.
Without our own visit data, the chain stops at "cited" and every visit number reads "-".

## Goal

A small script on the brand's site records visits.
Each visit is credited to the action that sent it, where one did:
- **a tagged satellite link** (`sg`): exact;
- **a backlink's site** (guest posts, outreach): by referring domain;
- **an AI engine** (ChatGPT, Perplexity, Gemini, Claude, Copilot);
- **search** or **direct.**

The Outcomes tab shows real visits per action.
No cookies, and no personal data stored.

## User stories

- As a brand owner, I want to see how many visits each backlink and each AI engine sent, so I know what is paying off.
- As a brand owner, I want this without a cookie banner for basic analytics.
- As Signalor, we want this data in our own database, so it joins with actions, citations and later conversions.

## Requirements

### Must have

- **Script** (`signalor.js`, a few KB, no dependencies, no cookies, no `localStorage` for identity).
  - On page load it sends a pageview: page URL, referrer, UTMs, `sg`, screen width bucket.
  - On leaving the page (`pagehide` / `visibilitychange`, via `navigator.sendBeacon`) it sends engagement: seconds visible and maximum scroll depth.
  - Single-page apps: it sends a pageview on `history.pushState` / `popstate`.
  - It honours Do Not Track and Global Privacy Control (sends nothing).
  - The site key is read from the script tag (`data-site="<key>"`).
  - Patterns are borrowed from Umami (MIT), with its license notice kept if any code is copied.
- **Site key:** one public, per-brand key, separate from the crawler ingest token.
  - It is public by design: it sits in page source.
  - It can be rotated (old key stops working) and switched off.
  - It is stored hashed? No: it is public, so it is stored plainly. A short random id.
- **Ingest:** `POST /api/signals/collect/` (the request body may be sent as `text/plain` by `sendBeacon`).
  - It is **hostile by assumption.** The key must be active. The request's `Origin` (or `Referer`) host must be the brand's domain or a listed extra domain.
  - Strict schema with length caps (URL 2,048 characters, at most 20 events per batch, 16 KB body).
  - Server timestamps only.
  - Dedupe on a client event id (UUID) per site for 24 hours.
  - **Rate limits** (Redis, shared): per site key 600 events/min, per IP 120/min. Over the limit, the response is `429` with `Retry-After`. Fail open for this read-like ingest, but log it.
  - Always answers `204` on accept, so the script never retries noisily.
- **Visitor and visit without personal data:**
  - `visitor_hash = sha256(daily_salt + site_id + ip + user_agent)`. The salt is random per day, kept in Redis for 24 hours, then deleted, so a hash can never be traced back.
  - The IP address and user agent are never stored. Only the browser family, the device class and a country derived from the IP at ingest are kept.
  - A visit is the same visitor hash with less than 30 minutes since their last event.
  - Same-day journeys can be linked; anything longer needs consent (out of scope).
- **Attribution per visit**, from its first pageview, decided on the server:
  1. a valid `sg` → that placement (Direct);
  2. a referrer host equal to a live backlink action's `placed_on` → that action (Direct, by referring site);
  3. a referrer host matching an AI engine (reusing the crawler and engine-domain lists) → that engine;
  4. a known search engine → search;
  5. any other referrer → referral (with the host kept);
  6. no referrer → direct.
- **Storage:**
  - `TrackerSite` (org, key, extra domains, active, rotated_at, timestamps).
  - `TrackedVisit` (site, visitor_hash, started_at, last_seen_at, landing path, source, source_detail, action_id, engine, country, device, pageviews, engaged_seconds).
  - `TrackedPageview` (visit, path, at, seconds_visible, max_scroll), kept 90 days.
  - Daily rollups per site, action and source in `TrackedDaily`, rebuilt by Celery and kept indefinitely.
  - Indexes on (site, started_at) and (site, action_id, started_at).
- **Ledger:** visits per action fill `traffic.visits` (and `clicks` for tagged links, taken as tagged landings). Orders stay null until Feature 6.
  - When the brand has no active tracker site, traffic stays null, never zero.
- **Retention:** a daily task deletes pageviews and visits older than 90 days. Rollups are kept.

### Nice to have

- A first-party proxy path for Next.js sites (`/_sg/collect`), added by the GitHub Agent PR (Feature 5), so ad blockers that block third-party trackers miss fewer visits.

### Out of scope

- Conversions and revenue (Feature 6).
- Consent-mode 30-day attribution.
- Session replay and heatmaps.
- Shopify and WordPress plugins.
- The install page and the GitHub Agent PR (Feature 5).

## Data model

As above.
New migrations in `apps.signals`, additive only (no existing table changes).
Rollback is safe by dropping the new tables; nothing else references them.

## API changes

- `POST /api/signals/collect/`: public and hostile, `204` on accept.
  - Body: `{"site": "<key>", "events": [{"id": "<uuid>", "type": "pageview"|"engage", "url": "...", "referrer": "...", "seconds": 12, "scroll": 80, "w": 1280}]}`.
- `GET /api/signals/runs/s/<slug>/tracker/`: scoped. Returns the site key, the domains, whether events have arrived, and the last event time (for Feature 5's setup card).
- The action ledger's `traffic` is filled from rollups.

## UI changes

- No new screens in this feature (Feature 5 adds the setup card).
- The Outcomes numbers start filling once the script sends data.

## Edge cases

- Bots: user agents matching known crawlers (including the AI-bot list) are dropped at ingest. AI bots are already counted by Crawler Logs.
- A spoofed `Origin` from a script outside the browser: it passes the origin check but is capped by the per-IP and per-key rate limits. Visit counts are treated as reported, not verified (stated in the UI help).
- A forged `sg`: it resolves to nothing, and the visit falls back to referrer attribution.
- The same event sent twice (beacon retry): deduped by event id.
- A malformed or oversize body: `400`, nothing stored. A wrong site key or origin: `204` with nothing stored, so the endpoint gives no oracle for valid keys.
- Clock skew: server time only.
- The script blocked by an ad blocker: counts are a floor (stated in the UI help).
- Redis down:
  - dedupe and rate limits fail open, logged;
  - the daily salt falls back to a per-process value for the day, logged. Visits that day may split. Accepted.

## Testing criteria

- **Ingest:**
  - accepts a valid batch;
  - rejects an inactive key, a wrong origin, an oversize body, too many events and a malformed URL;
  - dedupes a repeated event id;
  - drops bot user agents;
  - returns `429` past the limits;
  - never stores the IP or user agent.
- **Attribution:**
  - a `sg` beats the referrer;
  - a guest-post host matches its action;
  - AI engines, search, referral and direct each classify correctly;
  - a forged `sg` falls back.
- **Visits:**
  - 30-minute sessions;
  - the daily salt changes the hash across days;
  - engagement updates the right pageview.
- **Ledger:** visits per action come from rollups, and a brand with no tracker stays null.
- **Scoping:** the tracker settings endpoint returns 404 for another brand.
- **Script:** unit tests for payload building, the DNT and GPC opt-out, and single-page-app navigation (vitest with jsdom in the frontend repo, or a small test harness).

## Dependencies

- Redis (rate limits, dedupe, daily salt): already in the stack.
- Celery beat (rollups, retention): already in the stack.
- `apps.signals.tagging` (Feature 3), the engine-domain list and the crawler bot list.
