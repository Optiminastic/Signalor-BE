# Spec: Signals - outcome engine (Epic Signals, Feature 8)

**Created**: 2026-11-30
**Status**: approved (user: "yaa", 2026-11-30; agent-platform roadmap Phase 10 slice)
**Author**: Arkit Karmokar
**Epic**: signals

---

## Problem

Fixes and content only ever read Waiting or Unknown.
Backlinks get Direct from tracked visits, but nothing judges whether a schema fix or an answer block moved anything.

## Goal

Every live action gets an honest, reproducible result from its before-vs-after numbers (Feature 7):
- **Direct**, **Likely**, **Mixed** or **No change**;
- **Waiting** when it's too early;
- **Unknown** when nothing is measured.

Each result comes with a plain reason.

## Rules (deterministic; no model decides a result)

- **Direct:** a backlink with at least one tracked visit through it. Unchanged, computed live.
- **Waiting:** not live, or live under **14 days**.
  AI engines usually take 2 to 3 weeks to pick up a change; this matches the Plan tab's impact window.
- **Unknown:** none of the action's signals is measured.
- **Fixes and content:** judged on the 30-day window once it has passed, otherwise the 14-day one.
  - A signal **moved** when its daily average after is ≥ 1.25 × before **and** at least +0.2 per day above it (so noise doesn't count; with a 0 baseline, ≥ 0.2 per day).
  - **Likely:** a signal moved, and no other fix or content action overlapped.
    Overlapping means: the same page, or either one is site-wide, and the other went live within 7 days before it or during its window.
  - **Mixed:** a signal moved, but another action overlapped, so credit is shared. The reason names it.
  - **No change:** measured, nothing moved.
- The reason names the signal and the numbers ("AI citations of your site rose from 0.3 to 1.1 a day").
  The strongest relative lift is the one shown.

## Storage and schedule

- `ActionOutcome` (migration 0004, additive) holds:
  - org, `action_id`, result, why;
  - the judged window, signal, before and after;
  - `computed_at`.

  It is unique per (org, action).
- `python manage.py run_signals_outcomes` runs nightly and is idempotent (upserts).
  It covers live fix and content actions from the last 180 days that are at least 14 days old.
- **The ledger:** live Direct for backlinks first, then the stored outcome, then today's fallback rules.
  It reads outcomes in one query.

## Out of scope

- Statistical significance testing.
- Seasonality.
- GSC (not daily per page).
- Backlink outcomes beyond Direct.

## Testing criteria

- **The classifier, pure:**
  - moved vs not, including thresholds and a zero baseline;
  - 14- vs 30-day window choice;
  - waiting under 14 days;
  - unknown when all signals are null;
  - likely vs mixed from overlaps.
- **Overlap rules:**
  - the same page;
  - site-wide overlapping a page;
  - a different page not overlapping;
  - timing.
- **The command:** writes and updates outcomes, skips backlinks and young actions, and is idempotent.
- **The ledger:** uses the stored outcome, while backlink Direct still wins.
