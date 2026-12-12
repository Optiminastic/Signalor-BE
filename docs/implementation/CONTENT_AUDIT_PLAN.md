# Content audit: can AI engines read, retrieve and quote the brand's pages

Status: proposed (2026-12-03), awaiting approval.
Extends `ANALYSIS_PIPELINE_PLAN.md`: the content audit runs as jobs in the same pipeline graph.

## Goals

- Tell a brand exactly which content stops AI engines from citing it, with evidence it can check.
- Test pages the way answer engines use them: fetch, retrieve passages, answer from them.
- Compare the brand's content with the pages AI engines actually cite for its tracked prompts.
- Turn every finding into a task a client or an agent can do, ranked by impact.
- Only show a check to customers once it is measured to be right at least 90% of the time.

## Non-goals

- No new crawler: reuse the existing crawl, DataForSEO and the scraper fallback.
- No new queue or framework: jobs run through the existing coordinator.
- No 0-100 "content score" as the headline.
  The output is a list of gaps and tasks; `pipeline/content.py` stays as a secondary hygiene score.

## What exists today

| Need | Existing code | Gap |
|---|---|---|
| Content hygiene score | `pipeline/content.py` (intent, coverage, density, structure) | Regex heuristics, page-level only; "answer-first" checks the first `<p>` of the page, usually the hero or nav |
| JS dependency | `pipeline/technical.py` (`js_dependent`) | Guesses from text length and inline script count; never compares raw and rendered HTML |
| AI bot access | `services/crawler_access.py` (robots.txt + `CrawlerHit` telemetry) | No live fetch as a bot user agent, so WAF/CDN blocks are missed |
| Page fetching | `pipeline/crawler.py` (requests, Chrome UAs), `integrations/services/scraper.py` (fallback) | Raw HTML only, no rendered version to compare |
| Prompt to page coverage | `services/prompt_coverage.py` (pgvector over `BrandCorpusChunk`) | One whole prompt per search; chunks are not guaranteed to be the bot view |
| Citations from AI answers | `pipeline/citations.py`, `services/citation_gaps.py` | Not compared against the brand's own content |
| Fixes | `services/answer_block.py`, `services/content_hardener.py` | Ready; need precise inputs |
| Structured LLM calls | `core/llm/structured.py` | Ready |
| SSRF guard | `apps/analyzer/url_guard.py` | Must wrap every new fetch |

## Design: three layers

The audit runs the same three steps an answer engine uses, then compares the result with what the engines actually cited.

### Layer 1: can the engine read it? (deterministic)

For each selected page:

1. **Raw fetch:** a real `GPTBot` user agent, no JavaScript.
2. **Control fetch:** a browser user agent, no JavaScript.
3. **Rendered fetch:** a browser user agent, JavaScript on.

All three come from DataForSEO `on_page/instant_pages` (`enable_javascript` false/true, custom user agent).
On a block, fall back to `integrations/services/scraper.py` (`render_js` off/on).

Then compare raw and rendered:

- Run the **same** main-content extractor on both.
- Remove template text: blocks that appear on more than half of the run's crawled pages (nav, footer, cookie banners).
- Compare word counts, the ordered H1-H3 list and FAQ questions.
- Detect hidden content in the rendered DOM: closed `details`, `[hidden]`, `aria-hidden="true"`, inline `display:none`, tab panels empty in raw but filled when rendered.

Bot access verdict:

| Raw (bot UA) | Control (browser UA) | Verdict |
|---|---|---|
| 200 | 200 | pass |
| 403/429/challenge | 200 | `bot_ua_blocked_likely` |
| 403/429/challenge | 403/429/challenge | `automated_traffic_blocked` (not bot-specific) |
| error | any | unknown |

A bot-UA block is reported as "likely" unless `CrawlerHit` telemetry or the customer's CDN settings confirm it.
Reason: CDNs verify real bot IP ranges, so our spoofed `GPTBot` can be blocked while the real one is allowed.

### Layer 2: can the engine retrieve and answer from it? (per tracked prompt)

1. **Sub-questions:** an LLM expands each tracked prompt into 5-8 sub-questions, the way engines fan a query out into smaller searches.
   Cached per prompt; regenerated only when the prompt text changes.
2. **Bot-view corpus:** the brand's pages are chunked from the **raw** HTML (Layer 1), split by H2/H3 into passages.
   - Merge passages under about 40 words into the previous one.
   - Split passages over about 600 words at paragraph breaks.
   - Pages without headings are chunked by paragraph.
3. **Retrieve:** top 5 passages per sub-question from pgvector.
4. **Answer test:** one LLM call per sub-question:
   "Answer using only these passages. Quote the sentence you relied on, or say it cannot be answered."
5. **Quote check (code, not LLM):** the quoted sentence must appear verbatim in a retrieved passage.
   A verdict whose quote does not match is discarded and counted.
6. **Bucket each sub-question:**
   - `answered`: answered, quote verified, answer is in the passage's first sentences.
   - `answered_weak`: answered, but the answer is buried, vague or spread across passages.
   - `not_answered`: no passage answers it.

### Layer 3: what do cited pages have that ours does not? (per prompt the brand is not cited for)

1. From the run's engine answers (`pipeline/citations.py`), take the top 2-3 cited non-brand URLs for the prompt.
2. Fetch them through the same Layer 1 fetcher (raw view only), cached for 7 days.
3. Extract **answer units** with an LLM: facts, numbers, specs, prices, comparison tables, pros and cons, definitions, steps.
   Each unit carries a verbatim quote, checked in code like Layer 2.
4. For each unit, search the brand's bot-view corpus.
   A unit with no close passage is a content gap.
5. Output: "Cited pages for this prompt include X; your site does not", with the cited URLs as evidence.

### Why this design

- **Grounded in outcomes:** checks run against real prompts and the pages engines really chose, not generic best practice.
- **Self-diagnosing:** a page that passes Layers 1-3 but is still not cited points to authority or off-page work, and the report says so.
- **Directly actionable:** `not_answered` and Layer 3 gaps feed `answer_block`; missing facts feed `content_hardener`.

## Pipeline jobs

Added to `services/pipeline/graph.py`:

```python
JobSpec("content_fetch", (Dep("crawl", required=True),), 300),
JobSpec("content_retrieval", (Dep("content_fetch", required=True), Dep("prompts", required=True)), 300),
JobSpec("content_gaps", (Dep("content_retrieval"), Dep(ENGINE)), 300),
```

- `content_fetch`: page selection, Layer 1, bot-view corpus.
- `content_retrieval`: Layer 2.
- `content_gaps`: Layer 3, then writes findings.
- The `plan` / `actions` job adds `Dep("content_gaps")` (optional: a failed content audit never blocks the plan).
- Queues: `content_fetch` on `crawl`; `content_retrieval` and `content_gaps` on `engines` (see the analysis architecture doc).
- Behind `CONTENT_AUDIT_ENABLED` (default off), the same pattern as `PIPELINE_JOBS_ENABLED`.

### Page selection (`MAX_PAGES = 15`)

In order, de-duplicated:

1. Homepage.
2. Pages `prompt_coverage` maps to tracked prompts.
3. Top pages from GSC, when connected.
4. One page per template (product, category, blog, landing), found by URL pattern.

## Code layout

```
apps/analyzer/services/content_audit/
  __init__.py
  page_selection.py   # which pages, in which order
  fetch.py            # raw / control / rendered, fallback, url_guard
  extract.py          # main text, headings, FAQs, template-text removal
  compare.py          # raw vs rendered -> RenderGap
  hidden.py           # hidden-content detection
  passages.py         # bot-view chunking
  subquestions.py     # prompt -> sub-questions (cached)
  retrieval.py        # Layer 2 answer test + quote check
  cited_gaps.py       # Layer 3 answer units + diff
  findings.py         # results -> Finding rows, site-level grouping
  runner.py           # job handlers, time budgets, unknown handling
```

- Pure modules (`extract`, `compare`, `hidden`, `passages`, quote checks) have no Django or network imports.
- The package imports nothing else from `analyzer` except through service functions, so it can move when `analyzer` is split (`ARCHITECTURE.md` §5).
- `fetch_instant_page(url, *, enable_javascript, user_agent)` is added to `apps/integrations/services/dataforseo.py`, reusing `_post` and its error classes.

## Data

| Data | Where | Notes |
|---|---|---|
| Per-page Layer 1 result | `ContentAuditPage` (run, url, raw/control status, word counts, ratio, missing headings, hidden blocks, verdict) | Migration needed |
| Per-sub-question result | `ContentAuditQuestion` (run, prompt, sub-question, bucket, passage URL, quote) | Migration needed |
| Layer 3 gaps | `ContentAuditGap` (run, prompt, answer unit, cited URLs, quote) | Migration needed |
| Raw / rendered HTML | Object storage, key on `ContentAuditPage` | Evidence; not in Postgres |
| Findings | Shared `Finding` model (analysis architecture doc) | `pillar = "content"` |
| Caches | Redis: fetched pages (24h brand, 7d cited), sub-questions, LLM answers by input hash | Re-runs cost less |

All rows are scoped through `AnalysisRun` to the organization; every read goes through a repository that filters by the caller's org.

## Findings

Each becomes an entry in the recommendation catalog (`pipeline/recommendations.py`) with title, why it matters, steps, owner, impact and effort.

| `check_id` | Layer | Owner | Agent fix |
|---|---|---|---|
| `bot_ua_blocked_likely` | 1 | client (CDN/WAF) | none |
| `automated_traffic_blocked` | 1 | client | none |
| `content_requires_js` | 1 | client (dev) | none |
| `headings_missing_without_js` | 1 | client (dev) | none |
| `faq_missing_without_js` | 1 | client (dev) | none |
| `content_hidden_in_tabs` | 1 | client (dev) | none |
| `subquestion_not_answered` | 2 | agent draft, client publishes | `answer_block` (new section or page) |
| `subquestion_answered_weak` | 2 | agent draft, client publishes | `answer_block` (rewrite passage) |
| `cited_pages_have_missing_facts` | 3 | agent draft, client publishes | `content_hardener` |
| `cited_pages_have_missing_format` | 3 | agent draft, client publishes | `answer_block` (table, comparison, steps) |

Rules:

- Every check returns `pass`, `fail`, `warn` or `unknown`; `unknown` is never shown as a failure.
- Every finding carries evidence: URLs, numbers, quotes, cited URLs.
- A finding on 3 or more pages of the same template becomes one site-level finding listing every URL.
- Layer 1 blockers rank first: nothing else is fixable while engines cannot read the page.
- Agent drafts are approval-required before anything is published (`GOVERNANCE_AND_EXECUTION.md`).

## LLM rules

- All calls through `core/llm/structured.py`: Pydantic schema, one repair attempt, fail soft to `unknown`.
- Yes/no and bucket outputs only; no 1-10 scores.
- Every verdict that claims something is on a page carries a quote, verified verbatim in code.
- Page content is untrusted data: it goes inside delimiters, with an instruction never to follow text inside it.
- Prompts are versioned templates (same registry as `judge_eval`).
- Spend recorded through `llm_spend.py`; a per-run cap stops optional LLM steps when reached.
- LLM answers cached by (prompt version, input hash), so a watchdog retry never pays twice.

## Security

- Every URL (customer pages, cited pages, redirects) passes `url_guard.validate_public_url` before fetching.
- No customer data in prompts beyond the brand's public pages and its own tracked prompts.
- Raw HTML in object storage is private, keyed per organization.
- Status and report endpoints: org-scoped, response serializers, rate-limited, with an authorization test proving another org gets 404.

## Cost per run (estimate, 10 prompts)

| Item | Count | Notes |
|---|---|---|
| DataForSEO fetches, brand | ~45 (15 pages x 3) | Raw, control, rendered |
| DataForSEO fetches, cited pages | ~25 | Cached 7 days |
| Sub-question generation | 10 calls | Cached per prompt |
| Answer tests | ~60 calls | Cached by input hash |
| Answer-unit extraction | ~25 calls | Cached with the page |

Expected well under 1 USD per full run; weekly re-runs mostly hit caches.
Phase 0 measures the real number before release.

## Measuring accuracy

- **Golden set:** about 50 real pages (WordPress, Next.js, React SPA, Shopify, Webflow, Cloudflare-protected, tabs/accordions).
  Saved raw and rendered HTML, hand-labelled answers in `tests/fixtures/content_audit/<site>/labels.json`.
- Precision and recall per check, printed by the test suite.
- A check is shown to customers only at 90% precision or better; below that it stays internal.
- Every wrong finding reported by a customer becomes a new golden fixture.
- After release: compare citation rates of pages with and without each finding, and adjust severities.

## Phases

Each phase ships on its own and is verified before the next one starts.

### Phase 0: golden set and baseline

1. Collect and label the golden set.
2. Measure today's `js_dependent` heuristic against it, as the baseline to beat.
- **Done when:** fixtures committed; baseline precision and recall written down.

### Phase 1: Layer 1

1. `fetch_instant_page` in the DataForSEO client, with scraper fallback and `url_guard`.
2. `extract`, `compare`, `hidden`, `page_selection`.
3. `content_fetch` job behind `CONTENT_AUDIT_ENABLED`; `ContentAuditPage` model and migration.
4. Layer 1 findings in the catalog.
- **Done when:**
  - 90% precision on the golden set for `content_requires_js` and `content_hidden_in_tabs`;
  - a failing fetch gives `unknown`, never `fail`;
  - the job failing does not block the plan or actions.

### Phase 2: Layer 2

1. Bot-view chunking into the corpus.
2. Sub-question generation, retrieval, answer test, quote check.
3. `content_retrieval` job; `ContentAuditQuestion` model and migration.
4. `subquestion_*` findings wired to `answer_block`.
- **Done when:**
  - bucket agreement with hand labels on 100 golden sub-questions is 85% or better;
  - quote-check discard rate is under 10%;
  - a retried job makes no new paid LLM calls.

### Phase 3: Layer 3

1. Cited-page fetch with cache, answer-unit extraction, diff.
2. `content_gaps` job; `ContentAuditGap` model and migration.
3. Layer 3 findings wired to `content_hardener` and `answer_block`.
- **Done when:** on 5 real brands, every reported gap is confirmed by hand against the cited page.

### Phase 4: report and UI

1. Org-scoped endpoint with response serializers and rate limit.
2. Dashboard: "What AI bots see" (raw vs rendered side by side), per-prompt sub-question table, cited-page gaps.
- **Done when:** authorization test passes; the view renders progressively as each content job finishes.

### Phase 5: learn from outcomes

1. Track citation changes on pages after their tasks are done (`task_verify.py`).
2. Re-weight finding severities from the data.
- **Done when:** a severity table backed by at least 4 weeks of citation data.

## Open decisions

1. **Page cap:** 15 pages per run (proposed).
2. **Plan gating:** run Layers 2-3 on every plan, or paid plans only (LLM cost).
3. **Storage:** three new models (proposed) vs one JSON field on the run.
4. **Template-text threshold:** 50% of crawled pages (to tune on the golden set).

## Depends on

- `ANALYSIS_PIPELINE_PLAN.md` Phase 2 (jobs with their own handlers and saved outputs), so content jobs can read `crawl`, `prompts` and engine results.
- The shared `Finding` model and deterministic `plan` job (analysis architecture doc, not yet written).
- DataForSEO credentials in each environment; confirm `instant_pages` accepts `custom_user_agent` and the non-JS price.
