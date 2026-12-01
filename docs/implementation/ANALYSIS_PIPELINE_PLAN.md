# Analysis pipeline: faster, never zero, with a real score

Status: approved (2026-12-01). Building Phase 1 and 2 locally; Phase 0 (production zeros) needs production access.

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

## Small jobs, each starting when what it needs is done

No single long process.
Every slow piece is its own background job; a job starts the moment the jobs it depends on finish.

```
crawl site (~45s)
 ├─> write prompts ─┬─> ask ChatGPT ───┐
 │                  ├─> ask Claude ────┤
 │                  ├─> ask Gemini ────┤   all 7 done (or timed out)
 │                  ├─> ask Perplexity ┼─────────────> SCORE (seconds)
 │                  ├─> ask DeepSeek ──┤                   ^
 │                  ├─> ask Grok ──────┤                   │ re-score when
 │                  └─> ask Llama ─────┘                   │ competitors land
 │                         └─> competitors from answers ───┘
 ├─> competitor search ────────────────────────────────────┘
 ├─> site checks ──> site findings (AI, ~1.5 min) ──> recommendations ──> task enrichment
 └─> site errors report
```

- **One job per AI engine.**
  - A slow engine (DeepSeek, Grok) only delays itself.
  - After 30s it is recorded as "no answer" and the score goes ahead without it.
- **Score** runs as soon as the engine jobs finish.
  - It runs again (seconds, no network) when competitors arrive, so share of voice fills in without delaying the first score.
- **Site findings** (the 2-minute AI call) runs in the background after the site checks.
  - The score never waits for it.
  - The repair retry is dropped.
- **Rival-site crawls** are removed: they only fed the retired GEO score.
- **Each job:**
  - saves its own result;
  - can be retried alone (safe to run twice);
  - has its own status (`pending`, `running`, `done`, `failed`).
- **The dashboard** shows each part as soon as it is ready, instead of one 0-100% bar.
- **Expected:** score in about 1.5 to 2 minutes (crawl ~45s, plus the slowest engine capped at 30s per prompt), with the action plan following in the background.

## How the jobs coordinate

### What exists today

- The analysis queue is RabbitMQ.
  - Quorum queue with a delivery limit, plus a dead-letter queue.
  - A job counts as done only when the worker finishes it (`acks_late`).
- The analysis Celery app has **no result backend**.
  - So Celery chords ("when all 7 engines are done") cannot be used as they are.
- Production runs one analysis worker container (2 slots).

### Design: the database is the coordinator, the queue only delivers

- **`PipelineJob` table:** one row per job per run.
  - Fields: run, kind (`crawl`, `prompts`, `engine`, `score`, `competitors`, `site_findings`, ...), key (e.g. the engine name), status, attempts, started_at, finished_at, error.
  - Unique on (run, kind, key).
- **One deterministic `advance(run)` function** decides what runs next: a job is queued when every job it depends on is finished (`done`, `failed` or `timed_out`).
  - It is called at the end of every job and by the watchdog.
  - No AI is involved: plain rules, unit-tested.
- **No double starts:** a job moves `pending -> queued` with a single conditional UPDATE (`WHERE status = 'pending'`).
  - If two workers call `advance` at once, only one wins.
- **"All 7 engines done" without a chord:** each engine job marks its own row finished, then calls `advance`.
  - The score is queued by whichever call sees all 7 finished: exactly once, thanks to the conditional UPDATE.
- **Safe redelivery:** a message for a job already `done` exits immediately.
  - RabbitMQ redelivering after a crash cannot run work twice.
- **Watchdog** (every minute, existing scheduler):
  - a job `queued` or `running` past its time limit is re-queued once, then marked `failed`;
  - then `advance` runs, so a crashed worker never stalls a run.
- **Failures don't block the score:** the score depends on the engine jobs being *finished*, not *successful*.
  - Only the crawl is required (a failed crawl takes today's partial-analysis path).
- **The dashboard** reads job statuses for progress and shows each part as it lands.

## Score engine

### Inputs (each 0-100, from the run's saved answers)

- **V** = AI visibility: share of AI answers naming the brand, averaged across engines.
- **S** = share of voice: the brand's visibility over the brand's plus its competitors'.
- **C** = citation share: links in AI answers pointing to the brand's site.
- **T** = sentiment: over answers naming the brand (50 = neutral).

### Weights (approved)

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
- **Sentiment needs 3+ naming answers:** with fewer, T is left out (approved), so a neutral 50 cannot inflate an almost invisible brand.
- **All inputs missing** means the score is `null` ("not enough data"), never 0.
- **Each score is a saved snapshot** per analysis (`RunScore`: inputs, weights, version), so changing the formula later never rewrites history.

Example, run 11: V 1.3, S left out (0 competitors), C 1, T left out (1 naming answer).
Score = (1.3 x 0.25 + 1 x 0.25) / 0.50 = **1.2**: AI engines barely know the brand, and the score says so.

## Never fall to zero

- **Last known good:** when a job fails or is still running, the APIs return the previous analysis's values, marked `stale` with their date, instead of 0.
- **Two analysis workers:** two worker containers on the `analysis` queue (not one with 2 slots), so one crash or stall does not stop analyses.
- **Watchdog:** a job stuck past its time limit is re-queued once, then marked `failed` (the dashboard keeps last known good).
- **Idempotent jobs:** each job can be re-run safely (replace-not-append writes keyed by run).
- **Per-engine time limit** (`PROMPT_ENGINE_TIMEOUT_SEC`, 30s; the slowest real answer was 22s): an engine that has not answered in 30s is skipped and recorded as "no answer", instead of holding the whole analysis.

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
- **Done when:** unit tests cover every rule (missing input, fewer than 3 mentions, all missing gives null), and run 11 gives 1.2.

### Phase 2: split into small dependent jobs

1. One background job per box in the diagram; Celery chains for "then", a chord for "when all 7 engines are done".
2. A job status table per run; the progress API reports each job.
3. Two worker containers on the `analysis` queue, plus the watchdog.
- **Done when:**
  - killing a worker mid-analysis still completes the run;
  - a failing engine or a failing site-findings job still produces a score.

### Phase 3: speed

1. Per-engine 30s time limit.
2. Drop rival-site crawls and the site-findings repair; site findings run in the background.
3. Competitor discovery (search + AI answers) feeds a re-score, so share of voice fills in without delaying the first score.
- **Done when:** score ready in 2 minutes or less on 3 real brands.

### Phase 4: last known good

1. APIs fall back to the previous analysis, marked `stale`, when the current job failed or is running.
- **Done when:** a forced job failure shows the previous numbers with a date, never zeros.

### Phase 5: fewer requests

1. Remove the duplicate backend calls found in Phase 0.
2. The dashboard Overview uses `/kpis/` only.
- **Done when:** requests per Overview load and AI calls per analysis are below the Phase 0 baseline.

## Decisions (2026-12-01)

1. Weights: share of voice 0.30, citation share 0.25, AI visibility 0.25, sentiment 0.20.
2. Sentiment counts only with 3 or more naming answers.
3. Two production worker containers: still to confirm (needs server memory).

## Depends on

- `refactor/remove-geo-score` (old score removed) and `feat/api-explorer` (`/kpis/`), both local and not yet pushed.
- PR #86 (competitors from AI answers), so share of voice has competitors to compare against.
