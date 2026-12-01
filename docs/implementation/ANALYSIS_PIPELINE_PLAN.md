# Analysis pipeline: faster, never zero, with a real score

Status: proposed (2026-12-01), waiting for approval.

## Goals

- A brand gets its score in about 2 minutes (today: 6.5 minutes on the3dprintingstore.in, run 11).
- One failing step never turns the dashboard into zeros.
- A Signalor score built only from what AI engines actually say about the brand.
- No AI or API call that the dashboard does not need.

## What is slow today (measured on run 11)

| Step | Time | Why |
|---|---|---|
| Crawl site + checks | ~45s | Fine |
| 10 prompts x 7 engines (70 calls, parallel) | ~65s | DeepSeek and Grok average ~16s per answer |
| "Site findings" AI call + repair retry | ~2 min | One call, run in sequence, blocks everything after it |
| Competitor search + crawling 5 rival sites | ~2.3 min | The crawl only fed the retired GEO score |
| Old AI-visibility probes (15 calls) | ~80s total | Already removed (branch `refactor/remove-geo-score`) |

Everything runs as one job on one worker container (`-Q analysis`, concurrency 2), so the score waits for steps it does not need, and one stuck job blocks the queue.

## The three lanes

```
            ┌──> Lane A: ANALYSIS (answers) ──> Lane B: SCORE      (~2 min)
 crawl ─────┤
            └──> Lane C: ACTION PLAN (tasks)                     (background)
```

- **Lane A, analysis:** prompts, AI answers, citations, competitors.
  - Only what the score needs.
- **Lane B, score:** pure maths over Lane A's saved data.
  - No network, takes seconds, safe to re-run.
- **Lane C, action plan:** site checks, site findings, recommendations, task enrichment.
  - Runs in parallel with Lane A; never delays the score.

Each lane has its own status (`pending`, `running`, `done`, `failed`), so the dashboard shows what is ready instead of one 0-100% bar.

## Score engine

### Inputs (each 0-100, from the run's saved answers)

- **V** = AI visibility: share of AI answers naming the brand, averaged across engines.
- **S** = share of voice: the brand's visibility over the brand's plus its competitors'.
- **C** = citation share: links in AI answers pointing to the brand's site.
- **T** = sentiment: over answers naming the brand (50 = neutral).

### Weights (proposal, to confirm)

| Input | Weight |
|---|---|
| Share of voice | 0.30 |
| Citation share | 0.25 |
| AI visibility | 0.25 |
| Sentiment | 0.20 |

### Rules that keep it honest

- **Score = sum(weight x value) / sum(weights of the inputs that are available).**
- **Missing is not zero:** an input that cannot be measured is left out and its weight shared by the others.
  - S is left out when the brand has no measured competitors (today S is a fake 100%).
  - T is left out when no answer names the brand.
- **Small samples pull sentiment to neutral:** T used = 50 + (T - 50) x min(1, mentions / 5).
- **All inputs missing** means the score is `null` ("not enough data"), never 0.
- **Each score is a saved snapshot** per analysis (`RunScore`: inputs, weights, version), so changing the formula later never rewrites history.

Example, run 11: V 1.3, S left out (0 competitors), C 1, T 50 with 1 mention.
Score = (1.3 x 0.25 + 1 x 0.25 + 50 x 0.20) / 0.70 = **15.1**.

## Never fall to zero

- **Last known good:** when a lane fails or is still running, the APIs return the previous analysis's values, marked `stale` with their date, instead of 0.
- **Two analysis workers:** two worker containers on the `analysis` queue (not one with 2 slots), so one crash or stall does not stop analyses.
- **Watchdog:** a lane stuck past its time limit is re-queued once, then marked `failed` (the dashboard keeps last known good).
- **Idempotent lanes:** each lane can be re-run safely (replace-not-append writes keyed by run).
- **Per-engine time limit:** an engine that has not answered in 25s is skipped and recorded as "no answer", instead of holding the whole analysis.

## Cut unwanted requests

- **Per analysis (backend):**
  - drop the site-findings repair retry;
  - drop the rival-site crawls;
  - keep the old probes removed;
  - find calls repeated per run (brand profile, brand kit).
- **Per dashboard load:**
  - the Overview reads one `/kpis/` endpoint instead of four;
  - measure requests per page and remove duplicates.

## Phases

Each phase ships on its own and is verified before the next one starts.

### Phase 0: diagnose and measure (no behaviour change)

1. Find why Rishi's account shows all zeros in production (data missing, a failed lane, or an API error).
2. Log the time of each analysis step and the number of AI calls per run.
3. Count API requests per dashboard page load.
- **Done when:** a written cause for the zeros, plus a baseline table of times, calls and requests.

### Phase 1: score engine

1. `services/score_engine.py`: pure function, inputs to score, with the rules above.
2. `RunScore` snapshot model and migration.
3. `/kpis/` returns the score with its inputs and which ones were left out.
- **Done when:** unit tests cover every rule (missing input, small sample, all missing gives null), and run 11 gives 15.1.

### Phase 2: split into three lanes

1. Lane A, B and C as separate tasks; A finishes by queuing B; C starts after the crawl.
2. Per-lane status on the run; the progress API reports lanes.
3. Two worker containers on the `analysis` queue, plus the watchdog.
- **Done when:** killing a worker mid-analysis still completes the run, and a failing Lane C still produces a score.

### Phase 3: speed

1. Per-engine 25s time limit.
2. Drop rival-site crawls and the site-findings repair; site findings run in Lane C.
3. Competitor discovery (search + AI answers) stays in Lane A, because share of voice needs it.
- **Done when:** score ready in 2 minutes or less on 3 real brands.

### Phase 4: last known good

1. APIs fall back to the previous analysis, marked `stale`, when the current lane failed or is running.
- **Done when:** a forced lane failure shows the previous numbers with a date, never zeros.

### Phase 5: fewer requests

1. Remove the duplicate backend calls found in Phase 0.
2. The dashboard Overview uses `/kpis/` only.
- **Done when:** requests per Overview load and AI calls per analysis are below the Phase 0 baseline.

## Decisions needed

1. The score weights above.
2. Whether sentiment counts at all when visibility is very low (a neutral 50 adds up to 10 points to an almost invisible brand).
3. Two worker containers in production (more memory on the server).

## Depends on

- `refactor/remove-geo-score` (old score removed) and `feat/api-explorer` (`/kpis/`), both local and not yet pushed.
- PR #86 (competitors from AI answers), so share of voice has competitors to compare against.
