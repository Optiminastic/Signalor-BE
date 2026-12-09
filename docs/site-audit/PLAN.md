# Site Audit as the signalor.ai analysis engine

Status: proposed, waiting for approval.
Branch: `feat/site-audit-overview` (backend and frontend).

## Goal

When a signalor.ai analysis runs, the Site Audit does the work instead of the current in-backend pipeline.
Everything the product shows comes from the Site Audit:

- Overview: score, AI visibility, share of voice, citation share, leaderboard, engines, prompts, citation changes, site errors.
- Competitors: the brands AI names most (the Site Audit leaderboard).
- Actions: one per Site Audit issue.
- Plan: built from those actions, as today.

## Why this fits the current code

The analysis already flows `AnalysisRun -> Competitor rows -> Recommendation rows -> UserAction (materialize_run_actions) -> plan (build_agent_plan)`.
Only the producer changes.
`materialize_run_actions`, `build_agent_plan`, the actions and plan pages keep working because they read `Recommendation` rows, which the Site Audit now writes.

## The Site Audit engines

| Engine | What it gives |
| --- | --- |
| CodoSEO | Page-level SEO checks (44), health score |
| SiteOne | Quality score, findings (performance, security, SEO, accessibility) |
| LibreCrawl | Crawl issues with affected pages |
| Lighthouse (Unlighthouse) | Performance, accessibility, best practices, SEO per page, failed audits with fix text |
| GEO Optimizer | AI readiness checks, schema, trust, brand entity |
| Prompts (Prompt Rank) | Buyer prompts answered by ChatGPT, Claude, Gemini, Perplexity, plus Google top 10 |

## Mapping onto signalor.ai's models

| Site Audit | signalor.ai |
| --- | --- |
| Overall percent, running engines | `AnalysisRun.progress`, `AnalysisRun.phase` |
| signalor.ai score (same pillars, weights and caps as `pipeline/aggregator.py`) | `AnalysisRun.composite_score` |
| Leaderboard brands | `Competitor` rows for the run |
| Each issue (CodoSEO check, SiteOne finding, LibreCrawl issue, Lighthouse audit, GEO recommendation) | One `Recommendation` row: severity -> priority, affected pages, evidence, fix text, stable `finding_code` |
| Overview data (KPIs, leaderboard, engines, prompts, citations, errors) | New `AnalysisRun.site_audit` JSON field, read by a new endpoint |

Severity to priority: critical -> high, warning -> medium, notice -> low.
`finding_code` is `<engine>:<check id>` so the same issue keeps one action across runs (action_sync's identity matching).

## From engine issues to actions

The engines name the same problem in different words and rate it with their own severity.
`apps/analyzer/site_audit/rules.py` is the one catalogue that decides, per kind of issue, the customer-facing name, pillar, priority, effort, whether the code agent may fix it, why it matters, and the fix steps.
`mapping.py` maps each engine's issues onto those kinds.

- Codes are `sa:<kind>` for catalogued issues, so CodoSEO and LibreCrawl reporting the same issue make one action with the pages of both.
- Uncatalogued issues keep the engine's wording under `sa:<engine>:<slug>`, with generic fix steps.
- H1 and server response time come from CodoSEO only (its per-page H1 list and measured response time, the numbers the Website tab shows). LibreCrawl's H1 and speed checks are dropped when CodoSEO ran: they flagged a page with 13 H1s as missing one, and used a 3 s speed bar.
- Speed uses Google's bands: under 800 ms is fine, over 1,800 ms is high priority.
- A 401, 403, 406, 429 or 999 means the server refused our crawler, not a broken URL. Those pages are dropped from link issues, and refused images become one low-priority "Some files refuse automated requests" item that is never auto-fixable.
- Server, speed and bot issues are Manual. Both auto-fix gates (`get_can_auto_fix`, `is_agent_fixable`) ask `mapping.is_code_fixable` first.
- Engine names and `sa:` codes never reach customers: the frontend shows the ACTION number instead.

## Phases

### Phase 1: Site Audit service in a Linux container

- Move the Site Audit code into this repo under `services/site_audit/` (engines, overview formulas, Prompt Rank, tests).
- Dockerfile with Linux builds of the tools: CodoSEO (official x86_64-linux release), SiteOne (Linux binary), Unlighthouse with Chromium, GEO Optimizer (pip), Prompt Rank.
- LibreCrawl runs as its own container (it ships a Dockerfile).
- Add both to `deploy/docker-compose.local.yml` on the internal network: no public port, called with a service token.
- One audit at a time, with a memory limit (Chromium needs about 1-2 GB).
- Done when: `docker compose up` and a test run on signalor.ai returns the same results as the Windows dashboard on :8040.

### Phase 2: Backend uses the Site Audit for analysis

- `apps/analyzer/site_audit/client.py`: adapter that starts a run and reads its progress (the only code that knows the service URL).
- `apps/analyzer/site_audit/mapping.py`: pure functions, Site Audit result -> score, `Competitor` rows, `Recommendation` rows, Overview JSON. Unit tests with recorded results.
- `run_single_page_analysis`: behind `SIGNALOR_ANALYSIS_ENGINE=site_audit`, call the Site Audit, write the run, competitors and recommendations, then the existing `materialize_run_actions`. The old pipeline stays as the fallback (`legacy`), so it can be switched back with one env var.
- Migration: `AnalysisRun.site_audit` JSONField (nullable, backward compatible).
- Endpoint: `GET /api/analyzer/runs/s/<slug>/site-audit/` returns the Overview JSON, with the same auth and project scoping as `runs/s/<slug>/`, and a test that another org gets 404.

### Phase 3: Frontend

- Overview: swap the data under the existing cards to the Site Audit endpoint (no new cards, no Run button).
- Competitors, actions and plan pages need no change: they read the rows Phase 2 writes.
- Further pages one at a time, as the user directs.

## Not covered by the Site Audit (decisions needed later)

- Sentiment: Prompt Rank does not rate sentiment. The card keeps its empty state.
- AI traffic: still Google Analytics.
- Daily prompt tracking history (Prompt Tracker page, 8 engines): separate feature, untouched for now.
- Brand profile, backlinks, shopping, socials: untouched for now.
- DeepSeek, Grok and Meta Llama: not in Prompt Rank yet (can be added via OpenRouter).

## Risks

- Chromium on the single prod server: memory. Mitigation: one audit at a time, a memory limit, Lighthouse capped at 6 pages and 100 seconds.
- Site Audit down: the analysis fails with a clear error. With `SIGNALOR_ANALYSIS_ENGINE=legacy` the old pipeline runs instead.
- Cost: Prompts costs about $0.20-0.30 per run (OpenRouter), counted in `llm_cost_usd` like today.

## Production

The Site Audit runs inside the production stack on the signalor.ai server (`deploy/docker-compose.yml`, services `site-audit` and `librecrawl`), on the internal network only.

- Images: built by `.github/workflows/deploy.yml` (`ghcr.io/optiminastic/signalor-site-audit`, `signalor-librecrawl`) and pulled on the server by the deploy job, like the app image.
- Memory: `site-audit` capped at 2 GB, `librecrawl` at 512 MB, one audit at a time, Lighthouse in one Chromium tab (`UNLIGHTHOUSE_CONCURRENCY=1`), so an audit cannot take memory Postgres needs.
- Coolify env: `SITE_AUDIT_TOKEN` (shared by both sides), `SITE_AUDIT_URL=http://site-audit:8040`, and `SIGNALOR_ANALYSIS_ENGINE`, which stays `legacy` until the containers are verified healthy, then becomes `site_audit`.
- Coolify keeps its own copy of the compose file: the two services must be added there too.
