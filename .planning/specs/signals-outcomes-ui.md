# Spec: Signals - Outcomes tab (Epic Signals, Feature 1)

**Created**: 2026-11-27
**Status**: draft
**Author**: Arkit Karmokar
**Epic**: signals

---

## Problem

Signalor takes actions for a brand (backlinks, satellite articles, fixes, content, outreach, Plan deliverables), but the dashboard never shows what those actions caused.
Brands can't tell which actions earned visits, orders or revenue, so they can't judge the work.

## Goal

A brand opens **Signals → Outcomes** and sees every action with its outcome chain, plus what backlinks earned in clicks, visits, orders and revenue.
This step runs on sample data so the screen can be reviewed before the backend (Features 2 to 8) exists.

## User stories

- As a brand owner, I want to see what each action Signalor took led to, so I can tell what is working.
- As an agency user, I want a backlink-by-backlink view of clicks, visits, orders and revenue, so I can show the client the return on off-page work.
- As either, I want to know how sure each result is (Direct, Likely, Mixed), so I don't over-trust a number.

## Requirements

### Must have

- A fifth group **Outcomes** in the Signals hub (`MonitoringTabs`), linkable as `?tab=outcomes`, with views **Actions** and **Backlinks**.
- **Actions view:**
  - **Summary strip:** actions taken, clicks from Signalor links, visits, orders, revenue (labelled "reported").
  - **Two cards:**
    - *Action progress:* how many actions are live, crawled, cited and converting.
    - *Visitor journey:* clicks → visits → add to cart → orders, with step conversion.
  - **Actions table:** date, action (type and title), page, by (Signalor or client), outcome chain, result label. Filters: action type and result.
  - **Row drawer:**
    - the outcome timeline with dates;
    - before vs after per signal at 7 / 14 / 30 / 90 days;
    - why the result has its label.
- **Backlinks view:**
  - a summary strip;
  - a table per backlink: placed on, article, date, clicks, visits, add to cart, orders, revenue, result.
- **Result labels:** Direct, Likely, Mixed, Waiting (too early), Unknown (no data). Each one has a word as well as a colour.
- **Unknown vs zero:** a missing number (signal not installed) shows "-" with a tooltip, never 0.
- **Sample data:** a "Sample data" badge on both views. Data comes through one hook so the API can replace it later.

### Nice to have

- Sort the tables by revenue or date.

### Out of scope

- Real data, the backend and the tracker (Features 2 to 8).
- Rollups into Plan, Overview and the weekly report (Feature 9).

## Data model

Frontend types only for now (`features/catalyst/signals/signals-types.ts`):
- `SignalAction`: id, kind, title, target URL, placed-on site (backlinks), actor, date, stage events (live, crawled, indexed, cited with dates), traffic (clicks, visits, carts, orders, revenue; each nullable for unknown), result label, why text, window rows.

## API changes

None in this step.

## UI changes

- `MonitoringTabs`: add the Outcomes group.
- New components under `features/catalyst/components/outcomes/`.
- The table and drawer reuse the Plan tab's clean table styles and `SideSheet`.

## Edge cases

- Traffic unknown (tracker not installed): numbers show "-", the result reads Unknown, and totals skip unknown values without counting them as zero.
- Action too recent for its first window: the result reads Waiting, and the drawer's later windows show "-".
- Filters that match nothing: "No actions match these filters."
- No backlinks: the Backlinks view shows an empty state explaining backlinks appear once the Growth Agent places them.
- Long titles and URLs truncate, with the full text on hover.

## Testing criteria

- **Unit:**
  - totals skip unknowns;
  - funnel conversion percentages;
  - action progress counts;
  - filters;
  - backlink rows include only backlink kinds;
  - money formatting.
- **Render:**
  - the table shows a chain and a label per row;
  - unknown shows "-";
  - the drawer shows the windows;
  - the Outcomes group is linkable from `MonitoringTabs`.
- **Checks:** lint, type-check, the full test suite, and a screenshot review in light mode.

## Dependencies

- The existing `MonitoringTabs`, `SideSheet`, Plan table styles and `InfoTip`.
