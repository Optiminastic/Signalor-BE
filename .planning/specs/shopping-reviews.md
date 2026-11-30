# Spec: Shopping - Reviews and ratings (Google and Trustpilot)

**Created**: 2026-11-30
**Status**: approved (user: "ya", 2026-11-30): $2/day cap, newest 50 Google + 40 Trustpilot, domain-matched Google listing
**Author**: Arkit Karmokar
**Epic**: signals (Shopping)

---

## Problem

AI shopping answers and shoppers both lean on reviews: Google reviews, Trustpilot and product ratings.
Signalor shows none of it, so a brand can't see its ratings, what people complain about, or which bad reviews still need a reply.
The user asked for reviews and ratings to live in Shopping (2026-11-30).

## Goal

A new **Shopping → Reviews** tab shows, per source (Google and Trustpilot):
- the rating, the review count, and how they changed since the last check;
- the star breakdown of recent reviews, and the reply rate;
- **reviews that need a reply:** 1 or 2 stars with no owner response, newest first;
- what reviewers praise and complain about (Google's own review highlights);
- **product ratings:** each product's Google Shopping rating and review count, from the existing Google Shopping check, at no extra cost.

## User stories

- As a brand owner, I want my Google and Trustpilot ratings in one place, so I know how I look to shoppers and AI answers.
- As a brand owner, I want to see unanswered bad reviews, so I can reply before they cost sales.
- As an agency, I want rating trends per client, week by week.

## Data source (docs read and sandbox checked, 2026-11-30)

- **Finding the Google listing (instant, one call):** `POST /v3/business_data/google/my_business_info/live` with `keyword` (the brand name) plus market location and language. Each item has `title`, `domain`, `url`, `cid`, `place_id`, `rating` and `category`.
  - **It's accepted only when the item's `domain` is the brand's domain** (or a subdomain of it). Otherwise the page says "No Google Business listing found for your domain". We never guess.
  - The match is stored, so it's looked up once.
- **Google reviews (two steps):** `POST /v3/business_data/google/reviews/task_post` (`cid`, location, language, `depth`, `sort_by: newest`), then `GET .../task_get/<id>`.
  - Business fields: `title`, `rating {value, votes_count}`, `reviews_count`.
  - Per review: `review_text`, `rating.value`, `timestamp`, `profile_name`, `owner_answer`, `owner_timestamp`, `review_url`, `review_highlights[] {feature, assessment}`.
  - Billed per task plus per 10 reviews.
- **Trustpilot reviews (two steps):** `POST /v3/business_data/trustpilot/reviews/task_post` (`domain`, `sort_by: recency`, `depth`), then `GET .../task_get/<id>`. Trustpilot pages are keyed by domain, so no search is needed.
  - Per review: `rating.value`, `title`, `review_text`, `timestamp`, `verified`, `user_profile.name`, `responses[]`.
  - Billed per task plus per 20 reviews.
- **Product ratings:** come from the Google Shopping check (`rating`, `reviews_count` per product). No new calls.
- **Price:** the sample tasks cost about $0.004 (Google, 50 reviews) and $0.00075 (Trustpilot). Those figures are from DataForSEO's examples, not a rate card, so confirm them before release.

## Requirements

### Must have

- **Each refresh fetches the newest 50 Google reviews and the newest 40 Trustpilot reviews.**
- **It runs weekly,** plus a manual refresh at most once a day.
- **It reuses the Google Shopping task machinery:**
  - submit, poll every 10 minutes with the same poller command, expire after 24 hours;
  - no resubmits, and no paid calls inside transactions;
  - conditional state updates.
- **Storage:**
  - `ReviewSource`: org, kind (`google` or `trustpilot`), external id (cid or domain), name, url, matched_at;
  - `ReviewSnapshot`: source, status, task id, rating, total review count, star breakdown of the fetched reviews, reply rate, highlights, cost, error, timestamps;
  - `Review`: snapshot, external review id, rating, title, text (plain, up to 1,000 characters), author name, posted_at, replied, reply excerpt, url.
  - Review rows are kept for 12 weeks; snapshot totals are kept for the trend.
- **Derived (deterministic, no AI):**
  - the star breakdown and reply rate, over the fetched reviews;
  - "needs a reply": 2 stars or fewer, with no owner answer or response;
  - the recent average (last 90 days of fetched reviews) against the overall rating;
  - the change since the previous snapshot.
- **Spend:** its own daily cap, `REVIEWS_DAILY_BUDGET_USD` (proposed $2), checked before every submit and live lookup. The real cost of each call is stored.
- **Endpoints**, scoped like every run endpoint:
  - `GET runs/s/<slug>/reviews/`: sources, the latest snapshot per source, a 12-week trend, and product ratings from the latest Google Shopping check.
  - `POST runs/s/<slug>/reviews/refresh/`: 202, 409 while running, 429 if too soon or over budget, 503 if not configured.
- **Frontend, Shopping → Reviews (the third tab):**
  - a summary strip: Google rating, Trustpilot rating, reviews needing a reply, reply rate;
  - one card per source: rating, count, change, a star breakdown (tick meters), and Google's highlights;
  - a "Needs a reply" table with source, stars, an excerpt, the date and a link;
  - a "Recent reviews" list with filters (source, stars);
  - a "Product ratings" table (Google Shopping) that links to the product drawer on Product pages.
  - Missing sources say so plainly, e.g. "No Google Business listing found for your domain" or "No Trustpilot reviews yet".

### Nice to have

- A "Write a reply" draft using AI, which only drafts and never posts.
- Products with no rating shown in Google Shopping are flagged in Product pages next to the "No rating" fix.

### Out of scope

- The text of individual Google Shopping product reviews (the sandbox has no sample data for it, so its format can't be checked yet; a later phase).
- Posting replies (that needs the Google Business Profile API and Trustpilot business accounts).
- Putting third-party reviews into a site's structured data. Google's rules forbid marking up reviews collected from other sites, so it's never suggested.
- Other review sites (G2, Yelp, Amazon).

## Edge cases

- **The brand name matches another business's listing:** the domain check rejects it, and the page shows "not found", not someone else's reviews.
- **No Trustpilot page:** the task returns no reviews, and the page shows "No Trustpilot reviews yet" rather than 0 stars.
- **Fewer reviews than requested:** the breakdown uses what came back and says how many.
- **Review text is third-party content:** it's stored and shown as plain text only.
- **Reviews in other languages:** shown as written. `original_review_text` is kept when Google translates.
- **A task fails or expires:** that source shows the error, and the other source still shows.
- **The budget is reached:** the remaining sources are skipped with a message.
- **Another brand's slug:** 404.

## Testing criteria

- The domain match on the Business Info lookup, parsing the review payloads (sandbox shapes), the star breakdown, reply rate and needs-a-reply rules, the recent average, and plain text.
- The lifecycle with the API mocked: lookup, submit, queued, collected, expired, failed, budget.
- Endpoints: scoping, 409, 429, 503, and the payload including product ratings.
- Frontend: render tests for the strip, source cards, needs-a-reply table and empty states.

## Dependencies

- DataForSEO Business Data API access.
- The poller schedule (`run_shopping_checks`, already planned), which also polls review tasks.
- Product ratings need a Google Shopping check.

## Decisions (2026-11-30)

1. `REVIEWS_DAILY_BUDGET_USD` = $2, separate from the other features.
2. The newest 50 Google and 40 Trustpilot reviews, weekly (`run_shopping_checks --weekly`) plus a manual refresh once a day.
3. The Google listing is accepted only when its website is the brand's domain.
