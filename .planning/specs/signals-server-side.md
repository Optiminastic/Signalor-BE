# Spec: Signals - server-side tracking for Next.js (Epic Signals, Feature 6b)

**Created**: 2026-11-30
**Status**: approved (user: "ok", 2026-11-30)
**Author**: Arkit Karmokar
**Epic**: signals

---

## Problem

Browser tracking misses visitors behind ad blockers, can be faked from outside, and its orders are only "reported".
The brands' sites are Next.js, and their middleware sees every request on the server, where nothing can block or fake it.

## Goal

On a Next.js site:
- **visits** come from the middleware (complete, can't be faked);
- **orders** come from the store's own server (verified).

The browser script stays for time on page, scroll, and stores without server reporting.

## Requirements

### Must have

- **One secret server token per brand,** derived and signed (no new column).
  - It covers the site and its current public key, so `signals_rotate_key` rotates it too.
  - It is shown only through the scoped tracker settings endpoint, and never written into repos or PRs (an environment variable: `SIGNALOR_SERVER_TOKEN`).
- `POST /api/signals/server/collect/` (`Authorization: Bearer <server token>`), at most 50 events and 64 KB per request:
  - `pageview`: url, referrer, ip, ua. Used to find or open the visit (same daily-salted hash as the browser), then the ip and ua are dropped.
  - `order`: order_id, value, currency, ip, ua. Linked to the shopper's open visit and stored as a **verified** purchase.
    - If the browser already reported the same order, that row is upgraded to verified, with the server's value.
  - `crawler`: path, ua. Stored as a `CrawlerHit` (the bot is re-derived from the ua), so one token and one endpoint cover the middleware.
  - Bots are dropped from pageviews. Rate limit: 3,000 requests per minute per token. Server time only. Strict validation; malformed input gets 400, a bad token 401.
- **No double counting:**
  - Once a site sends server pageviews, a browser pageview for the same visitor and path within 2 minutes is linked to the server pageview as an alias, not stored again.
  - Engagement events find pageviews by id or alias.
- **Middleware** (GitHub Agent install, `apps/signals/install.py`): also reports human page requests.
  - Only GET requests that accept HTML or are RSC navigations.
  - Skipped: prefetches (`next-router-prefetch`, `purpose: prefetch`), static files and bots.
  - Bot requests are reported as `crawler` events.
  - Fire-and-forget, never blocking the page.
- **Order reporting, option (a):** the setup card shows a server snippet for the order-success page (Next.js server component) and the environment variable to set.
- `TrackedConversion.verified`.
  - The sales summary reports verified orders and revenue.
  - The Shopping strip labels revenue **verified** when every order is verified, otherwise **reported**.

### Out of scope (follow-ups)

- **Option (b):** the AI fixer proposing the order snippet in a PR.
- Verifying crawler IPs against the bots' published ranges.
- Ingest alerts.

## Data model

Migration `0003`, additive:
- `TrackedPageview.alias_id` (UUID, unique, nullable);
- `TrackedConversion.verified`;
- `TrackerSite.server_pageviews_at` (when server pageviews started).

## Edge cases

- **A bad or rotated token:** 401, nothing stored.
- **An order with no matching visit** (a new day, or another device): stored as a direct visit's purchase, verified.
- **The same order reported twice by the server:** counted once.
- **Middleware without the browser script:** visits complete, no engagement data.
- **The browser script without the middleware:** unchanged behaviour.
- **IP and UA:** they arrive server to server, are hashed on arrival and are never stored.

## Testing criteria

- Token: valid, tampered, rotated.
- Server pageviews create visits with attribution from the referrer.
- A browser pageview after a server one becomes an alias; engagement still lands on it.
- A server order is verified, upgrades a browser-reported order, and is deduped.
- Crawler events are stored.
- Bots are dropped; limits and validation hold.
- The middleware source contains the prefetch filter and reads the env token.
- The sales summary has verified totals.
