# Site Audit service

The analysis engine for signalor.ai (see `docs/site-audit/PLAN.md`).
One URL goes in; six engines run at once and their results come back, plus the Overview numbers computed with signalor.ai's formulas.

| Engine | Tool |
| --- | --- |
| `codoseo` | CodoSEO (Rust binary, 44 page checks) |
| `siteone` | SiteOne crawler (quality score, findings) |
| `librecrawl` | LibreCrawl (its own container, called over HTTP) |
| `lighthouse` | Unlighthouse (Lighthouse on up to 6 pages, Chromium) |
| `geo` | GEO Optimizer (AI readiness of the homepage) |
| `prompts` | Prompt Rank (`prompt_rank.py`: ChatGPT, Claude, Gemini, Perplexity, Google) |

## Files

- `app.py`: the JSON API (no pages, no report files).
- `engines.py`: one runner per tool, time budgets, progress.
- `overview.py`: Overview numbers and the signalor.ai score (pure, tested in `test_overview.py`).
- `prompt_rank.py`: Prompt Rank, run inside the same container on 127.0.0.1:8020.
- `codoseo_checks.json`: CodoSEO's check list (bit -> id, severity, title), from its source.

## API

All `/api` requests need `Authorization: Bearer $SITE_AUDIT_TOKEN` when the token is set.

- `POST /api/start` with `{"url": "example.com", "max_pages": 100, "prompts": 4, "engines": [...]}` returns `{"id": "..."}`.
  Returns 429 with `Retry-After` while `SITE_AUDIT_MAX_RUNNING` audits are running.
- `GET /api/job/<id>` returns every engine's status and results, `percent` (0-100), `finished`, and `overview`.
- `GET /health` returns `{"ok": true}` (no token).

## Run locally with Docker

```bash
cp deploy/site-audit.local.env.example deploy/site-audit.local.env   # fill in the values
docker compose -f deploy/docker-compose.local.yml -f deploy/docker-compose.local.override.yml up -d site-audit librecrawl
```

The service has no host port; the backend reaches it at `http://site-audit:8040` on the compose network.

## Tests

```bash
cd services/site_audit && python -m pytest test_overview.py -q
```

## Limits that keep an audit under about 2 minutes

- 100 pages by default, 1 to 1,000 with `max_pages` (CodoSEO, LibreCrawl), 500 URLs (SiteOne), 6 pages (Lighthouse).
- LibreCrawl stops at 75 s, Lighthouse and GEO Optimizer at 100 s, keeping what they finished.
- One audit at a time per container (Chromium needs about 1-2 GB).
