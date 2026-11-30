# Spec: Signals - action ledger API (Epic Signals, Feature 2)

**Created**: 2026-11-27
**Status**: draft
**Author**: Arkit Karmokar
**Epic**: signals

---

## Problem

The Outcomes tab (Feature 1) runs on sample data.
The actions it should list already exist, but in four separate places that have never been joined:
- Growth Agent tasks;
- GitHub Agent pull requests;
- Shopify/WordPress auto-fixes;
- recommendations the client completed.

## Goal

One read-only endpoint returns a brand's actions from all four sources in one shape: what, where, when, who, how far it got.
The Outcomes tab switches from sample data to it.
Outcome numbers stay unknown until the tracker (Features 4 to 6) and the outcome engine (Feature 8) exist.

## User stories

- As a brand owner, I want every action taken for me, by Signalor or my team, in one list, so I can see the whole picture in one place.
- As an agency user, I want to see which actions are live and which are still waiting (an open PR, a task awaiting approval), so I know what is in progress.

## Requirements

### Must have

- `GET /api/signals/runs/s/<slug>/actions/?days=90` returns the brand's actions, newest first.
  - `days` is 1 to 365, default 90.
  - At most 500 actions.
- Scoped with `_scoped_run`: a verified caller only sees their own brand (404 otherwise), the same rule as the other run-scoped endpoints.
- Rate limited with `PollingThrottle`.
- **Sources** (one adapter each, read-only, no model changes):

  | Source | Included when | Kind | Actor | Live when |
  |---|---|---|---|---|
  | `GrowthTask` | `status=done` | by channel / tactic (see below) | Signalor | `verified_at`, else `updated_at` |
  | `GithubFixJob` | `status` open or merged | schema fix / content / technical fix | Signalor | merged (`updated_at`) |
  | `GeoImprovement` | `status=applied` | schema fix / content | Signalor | `applied_at` |
  | `UserAction` | `status` completed or verified | by `action_type` | Client | `completed_at` |

- **Growth kinds by channel:**
  - `satellite_content` → satellite article;
  - `guest_outreach` → guest post;
  - `owned_content` → content;
  - `owned_social` → social post;
  - `entity` and `directories` → listing;
  - everything else (outreach email, journalist requests, review requests, unlinked mentions, community) → outreach.
- **Response shape:** the same shape as the frontend's `SignalAction`, in snake_case:
  - `id` (`<source>:<pk>`, stable), `kind`, `title`;
  - `target_url`, `placed_on` (host of a backlink's published URL);
  - `actor`, `at`;
  - `stages`: live, crawled, indexed, cited. Only `live` is filled for now; the rest come in Feature 7;
  - `traffic`: all null;
  - `result`, `why`, `windows` (empty);
  - plus `source`, `status`, `evidence_url`.
- **Result, until the outcome engine exists:**
  - **waiting:** not live yet, or live less than 7 days ago.
  - **unknown:** otherwise. Outcomes are not measured yet, and the `why` text says so.
- **Graceful degradation:** if one source fails, the others still return, and `sources` reports `{"github_agent": false, ...}`. A failing source is logged and never takes down the endpoint.

### Nice to have

- `?source=` filter.

### Out of scope

- Plan deliverables (the Plan tab has no backend yet).
- Crawled / indexed / cited stages (Feature 7).
- Traffic, results and windows (Features 4 to 8).
- Storing the ledger (Feature 8 adds an outcome table keyed by the action id).

## Data model

None.
The ledger is assembled at request time from existing tables.
Each adapter selects only one org's rows inside the date window, with `select_related` to avoid N+1.

## API changes

New app `apps.signals` (services, views, urls), mounted at `/api/signals/`.

```json
GET /api/signals/runs/s/<slug>/actions/?days=90
{
  "actions": [
    {
      "id": "growth_task:812",
      "source": "growth_task",
      "kind": "satellite_article",
      "title": "Best trail running shoes for wet UK winters",
      "target_url": "https://brand.co.uk",
      "placed_on": "runnersdigest.co.uk",
      "evidence_url": "https://runnersdigest.co.uk/best-trail-shoes",
      "actor": "signalor",
      "status": "done",
      "at": "2026-10-28T09:12:00Z",
      "stages": [{"key": "live", "at": "2026-10-28T09:12:00Z", "detail": null}, {"key": "crawled", "at": null, "detail": null}],
      "traffic": {"clicks": null, "visits": null, "carts": null, "orders": null, "revenue": null},
      "result": "unknown",
      "why": "Live, but visits and orders are not measured yet.",
      "windows": []
    }
  ],
  "sources": {"growth_task": true, "github_fix": true, "auto_fix": true, "user_action": true},
  "days": 90
}
```

## UI changes

- `useSignalActions` fetches this endpoint through a service module, validated with Zod.
  The "Sample data" badge goes away once real data is shown.
- When the brand has no actions yet, the screen shows an empty state rather than sample data.

## Edge cases

- Brand with no actions: `actions: []`, and the screen shows the empty state.
- A source's app has no rows for the org (no Growth program, no GitHub install): that source simply returns nothing.
- A source raises (bad data, a missing table): it is logged, its `sources` flag is false, and the rest still return.
- `days` missing, non-numeric or out of range: clamped to 1 to 365, default 90.
- A slug for another brand, with a verified caller: 404.
- A done Growth task with no evidence URL: no `placed_on`.

## Testing criteria

- **Unit, per adapter:**
  - included statuses only;
  - kind mapping;
  - live date;
  - only the org's rows, inside the window.
- **Ledger:**
  - merge and sort;
  - the 500 cap;
  - result rules (waiting vs unknown);
  - a failing adapter is reported, not raised.
- **View:**
  - 200 with the documented shape;
  - a verified caller asking for another brand's slug gets 404;
  - `days` clamping.
- **Checks:** ruff, and the tests run as explicit module paths (this repo's Windows convention).

## Dependencies

- `_scoped_run`, `PollingThrottle`.
- The models listed above, all on `main`.
