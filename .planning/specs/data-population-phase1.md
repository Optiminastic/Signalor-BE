# Spec: Dashboard data population - Phase 1

**Created**: 2026-12-01
**Status**: approved (user answered with the test brand, 2026-12-01; building)
**Author**: Arkit Karmokar
**Epic**: backend data refactor

---

## Problem

On real brands the dashboard shows empty cards even when the data exists or could exist.
Production brand `dl1l2PScJDh26Fz8Y38Nbw` shows no competitors, no domain analysis and no site errors.
An audit of all 35 dashboard pages on a real analysis (vercel.com, same code as production, 2026-12-01) found four root causes:

1. **Domain analysis is never wired.**
   - The dashboard hard-codes an empty list ("Real categories arrive with the backend endpoint"), and the endpoint was never built.
   - Citation changes on the same page lists 40 cited sources.
2. **Site errors depend on SiteOne, which is off in production.**
   - The report is stored at `page_scores[].technical_details.checks.siteone`, and only when `SIGNALOR_USE_SITEONE` is set and its binary is installed.
   - Production has neither, so the card is always empty.
3. **Competitors are fragile.**
   - Rivals must appear in Serper search results, or they're dropped. For Vercel, the model chose Netlify, Cloudflare and AWS Amplify, and all three were dropped.
   - Thin search results or a failing Serper key leave a brand with zero competitors.
   - The brands AI engines actually name in their answers are never used.
4. **Rate limiting blanks cards.**
   - `GET runs/s/<slug>/prompts/` uses `ExpensiveThrottle` (10 a minute), which is meant for creating prompts.
   - Every dashboard page reads the list, so normal navigation gets 429s and cards render empty.

## Goal

For every brand with a finished analysis:
- domain analysis, site errors and competitors are populated;
- no dashboard read is throttled during normal navigation;
- where data truly can't be produced, the card says why (Phase 2 deepens this).

## Requirements

### 1. Domain analysis (new endpoint and dashboard wiring)

- **`GET runs/s/<slug>/domains/`:** every domain cited in the run's AI answers that name the brand, with its citation count and category.
  - Categories, already defined by the dashboard: `brand, blogs, news, social, encyclopedia, education, unclassified`.
- **Classification, cheapest first. Results are cached globally per domain** (domains are public facts, so they're shared across brands, with no tenant data):
  1. **the brand's own domain:** `brand`;
  2. **rules:** known lists (wikipedia, britannica: encyclopedia; reddit, x, youtube, linkedin, quora: social; .edu, .ac.*, coursera: education; major news outlets: news; medium, substack, dev.to, blogspot, wordpress.com: blogs);
  3. **the rest:** one batched model call classifies them into the fixed categories **from the domain name** (decided while building: fetching up to 40 homepages per brand added crawling and latency for little gain), in the background, deterministic in format. Anything that fails stays `null` (shown as "classifying").
- **Model:** `DomainCategory(domain unique, category, source rules|model, classified_at)`, which is additive.
- **Dashboard:** `useOverviewData` uses the endpoint in place of `domainAnalysis([])`. The card UI is unchanged.

### 2. Site errors without SiteOne

- **When SiteOne isn't configured, the analysis builds the same report shape from Signalor's own checks** and stores it at `checks.siteone`, with `source: "signalor"`. The dashboard needs no change.
- **Pages checked:** the home page plus up to 11 internal links or sitemap URLs (12 in total, matching SiteOne's `max_urls=12`), fetched politely with the existing SSRF-guarded fetcher.
- **Findings**, with the same severities:
  - **critical:** 4xx or 5xx pages, broken internal links, noindex on the home page, AI crawlers blocked;
  - **warning:** redirect chains, missing title or meta description, a missing or duplicate H1, slow TTFB (over 1.5s), mixed content, no HTTPS;
  - **notice:** thin content, no canonical, a missing OG image.
- **Counts:** `broken_links`, `redirects`, `security_findings`, `pages_crawled`.
- **SiteOne, when enabled, still takes precedence.**
- **Production:** `SIGNALOR_USE_SITEONE` stays off until the binary is in the image (a separate infra decision).

### 3. Competitors from real AI answers

- **A second grounded source:** brands that AI engines name in answers to the brand's tracked prompts.
  - **Candidates** are only (a) domains cited in those answers, other than the brand's own, and (b) brand names extracted from the answer text.
  - **The model picks direct competitors only from that candidate list** (the same grounding rule as the Serper path: it never adds from memory).
- **Merge:** Serper-validated rivals plus AI-named rivals, deduplicated by domain, up to 5, ranked by relevance and frequency in answers. Each rival records its `source` (search, ai_answers or both).
- **The AI-named step runs after prompt tracking in the analysis,** and also when prompts are rechecked, so a brand with zero search-validated rivals still gets the ones AI names.
- **Zero competitors only when neither source finds any,** and the run records why (feeds Phase 2).

### 4. Throttle fix

- **`PromptListCreateView`:** `PollingThrottle` (120 a minute) for GET, `ExpensiveThrottle` for POST (via `get_throttles`).
- **The same audit for every dashboard GET** that currently uses Expensive or AuditStart throttles (IndexNow was also seen throttled). Reads use Polling; writes and starts keep their limits.

## Out of scope

- Phase 2 (data health per analysis: why a card is empty, surfaced in the dashboard).
- Installing the SiteOne binary in the production image.
- Rewriting other endpoints that already populate correctly (33 endpoints were fine in the audit).

## Edge cases

- **A run with no citations:** the domains endpoint returns empty, and the card shows "No cited sites yet" (true).
- **The model is unavailable during classification:** domains stay `null` ("classifying"), and the next request retries in the background. No guessing.
- **A site that blocks our crawler (429 or 403) for site errors:** that's recorded as a finding ("site blocks crawlers"), not "no errors".
- **An answer naming only the brand itself:** no AI-named candidates, so the Serper path alone applies.
- **A competitor that's a marketplace or directory** (amazon.com, g2.com): excluded by the existing marketplace and directory rules.
- **Another brand's slug:** 404 on the new endpoint (scoped like every run endpoint).

## Testing criteria

- Domain rules, brand detection, cache reuse, the model batch with a failure leaving `null`, and endpoint scoping.
- The site report builder on fixtures: severities, counts, the blocked-site finding, SiteOne precedence, and the shape matching the dashboard's `siteoneReportSchema`.
- Competitor extraction from answers (citations plus names), grounding (the model output filtered to candidates), the merge and dedupe, and zero only when both sources are empty.
- Throttles: GET prompts at 120 a minute does not 429 under the dashboard's call pattern, and POST stays at the expensive limit.
- **Before / after:** re-run the dashboard audit on vercel.com and the production brand's site, with the domains, site errors and competitors cards all populated.

## Delivery

One backend PR (branch `feat/data-population` off `main`) plus one small frontend PR (domains wiring), each verified as before and opened to `main` with rishi as reviewer.
