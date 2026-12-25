# Phase 2 - Agent runs and connectors

**Status:** 2a implemented (approved 2026-12-12); 2b connectors not started.
**Roadmap:** Phase 2, "Agent framework and connectors" (`IMPLEMENTATION_ROADMAP.md`).
**Depends on:** Phase 1 control foundation (approvals, `Channel` prepare/execute, audit), which is in place.

## 1. Goal

Let the Growth Agent do useful work on its own, on a schedule, using the brand's data and connected tools.
Every external action still goes through the Phase 1 path: `Channel.prepare`, owner approval, `Channel.execute`.
Agents think and plan; deterministic services decide what may happen.

What the owner sees after this phase:

- A weekly "content review" run that reads the brand's latest signals and adds well-reasoned tasks to the Calendar.
- A run history in Agent mode: what each run looked at, what it changed, what it cost, and why it stopped.
- More tools to connect (Phase 2b), usable by runs for reading, and for writing only through approval.

## 2. What exists and is reused

| Need | Existing code | Use |
| --- | --- | --- |
| Tool table | `services/chat/tools.py` `_TOOLS` (name, description, schema, handler) | Becomes the one registry for chat and runs; each tool gains a `kind`. |
| Tool-calling call | `core/llm/client.py` `ask_llm_with_tools` | Used by runs; the chat's duplicate copy in `chat/llm_tools.py` is removed. |
| Plan and calendar | `planning/plan.py`, `GrowthTask` | New planning tools write here, inside the plan's rules. |
| External actions | `execution/channels.py` `REGISTRY`, `GrowthAction`, `ApprovalDecision` | Unchanged; runs never call `execute`. |
| Scheduling | `scheduling/tick.py` per-brand tick | Enqueues due routines, like the month rollover. |
| Queues | `growth.background` (Celery on RabbitMQ) | Runs execute here, never in a web request. |
| Audit | `AgentActionLog`, `execution/audit.py` | Run start, finish and every change are logged. |
| Usage metering | `core.llm.usage.attributed` | Per-run token and cost attribution. |

Kept from Avora: one registry with tool kinds, typed failures with hints, budgets, post-change verification, idempotent scheduling, `SKIP LOCKED` claiming, and a replay model for tests.
Improved on Avora: tool metadata in one place (Avora splits it over three files), no in-process progress state (runs are read from the database), a compacted transcript (Avora's grows without limit), and one loop shared by chat and runs.

## 3. Architecture

### 3.1 Layers

```
            chat turn (AgentMessage)            scheduled / manual run (AgentRun)
                     |                                      |
              services/chat/agent.py                services/runs/runner.py
                     \                                      /
                      \---- services/agent/loop.py (one loop) ----/
                                   |        |         |
                              policy.py  budget.py  transcript.py
                                   |
                       services/agent/registry.py (one tool table)
                                   |
             read / check / plan / edit / control handlers (existing services)
                                   |
                 planning, tracking, keywords, ... and the Phase 1 Channel path
```

- **One loop** (`agent/loop.py`) drives both the chat and runs, so a fix or a safeguard lands in both.
  It knows nothing about Django requests or persistence: it takes a model, a policy, a budget and a step callback, and returns an outcome.
- **One tool table** (`agent/registry.py`): each `Tool` has its name, description, JSON schema, handler and `kind`, in one place.
  The chat's `tools.py` becomes a thin adapter over it.
- **Policy in code** (`agent/policy.py`): a pure function decides, before every call, whether a tool may run for this caller (chat or a routine) and how often.
- **Model behind a port** (`agent/model.py`): `ModelClient.complete()` returns a typed `ModelTurn` with tool calls and the call's real cost.
  `OpenRouterModel` wraps `core.llm.ask_llm_with_tools`; `ScriptedModel` replays fixed turns for tests and evals, with no network.
- **Persistence outside the loop** (`runs/runner.py`): the runner claims the run, feeds steps to the database through the callback, verifies, and finalizes.

### 3.2 Tool kinds

| Kind | Examples | Chat | Routine run |
| --- | --- | --- | --- |
| `read` | `get_overview`, `get_keywords`, `get_prompt_presence`, `search_brand_knowledge` | yes | yes |
| `check` (starts a paid or slow check) | `check_ranks_now`, `refresh_keywords_now`, `find_guest_sites` | yes | no (runs read results the brand tick already gathers) |
| `plan` (adds work to the calendar) | new `add_calendar_task` | yes | yes, capped |
| `edit` (changes the owner's existing tasks) | `skip_tasks`, `restore_tasks`, `move_task` | yes | no |
| `control` (program settings) | `pause_program`, `resume_program`, `skip_channel`, `set_uplift_target` | yes | no |
| `external` (send, publish, post) | none | never | never |

External work only exists as a `GrowthTask` that a channel prepares and the owner approves (Phase 1).
A tool without a kind cannot be registered.

### 3.3 Tool results

Every handler returns a `ToolResult`: `ok`, `data`, or a typed `failure` (`not_found`, `invalid`, `limit`, `not_allowed`, `unavailable`) with a short hint.
Invalid names come back with the nearest valid options, so the model corrects itself instead of guessing.
Results are rendered to the model under a size budget and marked when truncated.
Writes return the ids they changed, which the verification step re-reads.

### 3.4 Loop guarantees

- Every tool call gets exactly one result message, including refusals, so the transcript always stays valid.
- Stops on `finish`, the step, cost or time budget, the model failing, or two refusals in a row.
- Near the step limit the model is told to wrap up.
- The transcript sent to the model is compacted: the system prompt, the goal and the latest turns, with tool results from older turns shortened.
- Nothing in the loop retries an external action, because the loop has none.

### 3.5 Runs (`services/runs/`)

- `routines.py`: the built-in routine catalogue (first: `weekly_content_review`) with its goal, policy, budget and default weekday; `ensure_routines(program)`.
- `scheduler.py`: `enqueue_due(program, today)` creates one queued run per routine per day (unique `idempotency_key` `routine:<id>:<date>`), called from the brand tick.
- `recap.py`: what a run is told about the routine's last run. See 3.5a.
- `runner.py`: claims a run (`select_for_update(skip_locked)`), builds the context, drives the loop, records steps, verifies changes, and finalizes the status and Activity line.
- `recovery.py`: a run left `running` past its time budget plus a margin (a worker died) is marked `failed` with reason `stale`.

### 3.5a Run recap (2026-12-24)

Every run used to start cold: the prompt held the brand, memory and dashboard, and nothing about earlier runs.
`recap.block(program, routine_key)` now adds one section to the run's system prompt (`context.py`, `{previous_run}`).

- Which run: the newest run of the same routine and brand that is `succeeded`, `stopped` or `needs_review`. A `failed` run judged nothing and is skipped. The run being started is `running`, so it never recaps itself.
- What it says: the date, the status, the run's own summary, and one line per task it added (`changed_task_ids`, at most 10).
- Owner feedback per task, from stored rows only: the task's status (done, waiting for approval, still planned, failed), the skip note in `result_payload["skipped"]`, the owner's latest stated reason on a rejected draft (`ApprovalDecision.reason`), or "removed from the plan" when the task is gone.
- Guidance to the model: do not repeat the work; skipped, rejected or removed work is feedback; done or approved work shows what the owner wants more of.
- Tenant isolation: tasks and decisions are read scoped to the brand, so an id from another brand reads as removed and never shows its title or reason.
- Untrusted text: the summary, titles and reasons are stored text that a model or a person wrote. Each is cut to one line and a fixed length (600, 120 and 200 characters), and the section is labelled a record, not instructions. It guides choices only: policy, caps and approvals stay in code.
- Cost: three queries per run start (the run, its tasks, the rejections), no model call, no migration, no API change.
- Tests: `test_run_recap.py` (17).

Not done: the chat does not show the recap, and the recap covers one earlier run, not a history.

### 3.6 New planning tool: `add_calendar_task`

- Adds a `GrowthTask` to the active plan.
- Validates the tactic against `tactics.TACTICS`, the channel against the runnable `REGISTRY`, and the date against the plan's range.
- Refuses duplicates of done or open work with the same tactic and target.
- Caps: at most `RUN_MAX_NEW_TASKS` (default 5) per run, and the plan's weekly cap (6).
- Stores the evidence the model cited in `rationale`, and the run id in the Activity log.

### 3.7 Models (one additive migration, in `models_runs.py`)

- `AgentRoutine`: program, key, enabled, weekday, `last_run_on`.
- `AgentRun`: program, routine (nullable for manual runs), trigger, status, `idempotency_key` (unique), budgets, steps, tokens, cost, stop reason, summary, started and finished times.
  Statuses: `queued`, `running`, `succeeded`, `failed`, `stopped`, `needs_review`.
- `AgentRunStep`: run, index, tool, kind, arguments (secrets never stored), verdict (`ran`, `refused`, `failed`), short result, duration.
  Append-only.

Tenant scope: every row hangs off `GrowthProgram` (one per organization); every API read goes through `programs.get_program(email, slug)`.

### 3.8 Shared model call

`core.llm.ask_llm_with_tools` gains usage and cost in its return value (additive) and logs usage.
The chat's duplicate copy (`services/chat/llm_tools.py`) is deleted.

### 3.9 Connectors (Phase 2b, after 2a ships)

- A `ConnectorProvider` interface: list connections, list actions, read, prepare-write.
- First implementation: Composio (managed OAuth; tokens held by the provider; Signalor stores only a connection reference per organization).
- Native connectors stay as they are (GA4, GSC, WordPress, Shopify, GitHub, Gmail, Slack).
- Read actions become `read` tools.
- Write actions become a new channel `connector_action` with `prepare` (exact payload, destination) and `execute`, so approval, idempotency and audit apply unchanged.
- The integration views move off `AllowAny` with a client-sent email before any new provider ships.

## 4. API (additive)

- `GET programs/<org>/runs/` - recent runs (paginated).
- `GET programs/<org>/runs/<id>/` - one run with its steps.
- `POST programs/<org>/runs/` - start a manual run of a routine (rate-limited, one at a time per brand).
- `GET/PATCH programs/<org>/routines/` - list routines, enable or disable, change weekday.

All use the existing signed Growth proxy auth and `get_program` scoping.

## 5. Tests

- Policy: an `external` tool is never offered or run; unknown tools are refused; caps hold.
- `add_calendar_task`: validation, duplicates, caps, date range.
- Idempotency: the same routine twice on one day makes one run; two workers claim one run once.
- Budgets: step, cost and time limits stop the run with the right status.
- Verification: a claimed change that did not land ends as `needs_review`.
- Tenant isolation: another owner cannot list, read or start runs (404).
- The model is mocked in every test; no network.

## 6. Risks

- Cost: bounded per run and per brand; runs only on the weekly schedule or a manual start.
- Plan noise: new tasks are capped and deduplicated; the owner can skip any.
- Prompt injection from tool results: results are passed as data, the system prompt says so, and policy is enforced in code regardless.

## 7. Progress

2a, implemented:

- [x] Shared runtime `services/agent/` (registry with kinds, policy, results, model port, budget, transcript, loop).
- [x] The chat runs on the shared loop and registry; `services/chat/llm_tools.py` removed.
- [x] `core.llm.ask_llm_with_tools` returns usage and cost.
- [x] `add_calendar_task` with validation, duplicate and weekly caps, audit entry.
- [x] Models and migration `0032_agent_runs` (additive).
- [x] Routines catalogue, scheduler (brand tick step `agent_routines`), runner, recovery (scheduler round).
- [x] API: runs list, start, detail; routines list and update.
- [x] Activity lines `agent_task_added` and `agent_run_finished`.
- [x] Tests: `test_agent_runtime.py`, `test_agent_runs.py` (45), plus existing chat suites.

- [x] Chat experience (reference design from the owner, 2026-12-12):
  - Live progress while a reply is written ("Working · Used 2 tools · Reading the positioning report…").
  - "Thought for 14s" and "Used 4 tools · scanned 1,240 citations" (tool headlines via `Tool.stat`).
  - `draft_outreach` (kind `draft`, chat only): cited third-party pages that leave the brand out become outreach drafts, shown as live cards ("Created Draft", "Linkedin details", "Add contact").
  - LinkedIn leads from Apollo or Hunter when a site shows no email.
  - Composer: connected tools and tool count, "Do anything…", Think (Opus, larger budget) and Search (`search_web`, kind `web`, only when switched on).
  - Drafts stay in Signalor's Approvals; nothing is written to Gmail until the owner approves a send.

- [x] Calendar shows what the agent is working on now (drafting, queued to draft, or sending) and each task's flow: planned, writing the draft, your approval, sending or publishing, done; with the draft's history and the agent's log (`GET programs/<slug>/tasks/<id>/flow/`, `services/execution/task_flow.py`).

- [x] Brand context audit (2026-12-12): the chat and runs now start with the brand card (`execution/brand.py` `brand_block`); `search_brand_knowledge` falls back to the brand profile; tool results are capped at 20,000 characters (a full plan fits); unread tool results are never shortened.

- [x] Findings to Calendar (2026-12-12, `services/findings/`): site and setup problems become owner to-dos (channel `owner_todo`, migration `0033`), one per kind, refreshed as they change, closed when the agent sees them fixed, quiet for 14 days after a dismissal. Detectors: site down, homepage noindex, crawlers blocked, sitemap missing, pages missing from the sitemap (homepage links and Search Console pages, each confirmed live), pages to request indexing, pages dropped from Google, tools that planned tasks are waiting on. `entity_schema` is now an owner to-do instead of a task no channel ran. The Calendar shows task types and the agent's weekly routines.

## 7a. Switches (both default to off)

- `GROWTH_AGENT_ROUTINES_ENABLED=true`: the agent's scheduled runs (the weekly content review). The owner's "Run now" works either way.
- `GROWTH_FINDINGS_ENABLED=true`: site and setup problems become "Website fix" to-dos on the Calendar.

Month rollover, weekly tracking from the scheduler, the Calendar, Approvals, the chat changes and brand context are always on.

Remaining:

- [x] Agent mode UI: Runs tab with routine switch and weekday, Run now, run history and each run's steps.
- [x] 2b connectors, read side (2026-12-14): `services/connectors/` (Composio provider behind `ConnectorProvider`, per-brand user id, read-only enforced from the provider's own tags), endpoints `programs/<slug>/connectors/`, chat tools `list_connected_apps`, `find_app_actions`, `read_from_app` (kind `app`, chat only), "More apps" on the Integrations page. Needs `COMPOSIO_API_KEY`; without it nothing is offered.
- [ ] 2b connectors, write side: a `connector_action` channel so writes to an app go through a draft and the owner's approval.
- [ ] Move the older integration views off `AllowAny` with a client-sent email.

## 8. Out of scope

- Multi-agent orchestration (roadmap Phase 6).
- Browser automation.
- Any change to approval defaults or to how channels send.

## 3.6 Routines the owner makes

The owner can write a routine of their own: a name, what to check in their own words, and a weekday.
The idea comes from the ads agent's chat routines; the code is Signalor's own.

- Stored on `AgentRoutine` (`title`, `instruction`, `can_plan`), with a key of the form `custom-<id>`.
- `POST programs/<slug>/routines/` creates one, `DELETE programs/<slug>/routines/<key>/` deletes it.
- Built-in routines can be switched off, never deleted.

What a custom routine may do never comes from its text.

- Read only (`policy.BRIEF`) by default.
- Read and add up to five tasks (`policy.ROUTINE`) when the owner turns on "may add tasks".
- A fixed budget: 12 steps, $0.40 and 10 minutes a run.
- At most 10 custom routines per brand, 600 characters of instruction each.

The instruction is quoted in the run's goal as the owner's words, with a line that it cannot grant more permissions.
Connected apps (`ToolKind.APP`) stay chat only, so a routine cannot read them.

Migration `0038_custom_routines` is additive.
