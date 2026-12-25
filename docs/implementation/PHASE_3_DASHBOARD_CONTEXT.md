# Phase 3 - Dashboard context for the Growth Agent

Status: Phases A to D built, not yet deployed. The live eval has not run (see section 7).
Owner approval: plan approved in chat on 2026-12-23.

## 1. Goal

The agent answers questions about everything the Signalor dashboard shows, not only its own month plan.
Its numbers always match the dashboard pages.

## 2. Problem found

- Every chat turn started from a static prompt and a 2,000-character brand card.
- The agent's tools read only `apps.growth_agent` tables.
- No tool read AI visibility KPIs, the Signalor score, recommendations, the Actions task list or Google Analytics.
- Prompt Tracker and Competitors were visible only through the agent's own weekly reports.

## 3. Architecture

### 3.1 Context layer (`apps/growth_agent/services/context/`)

- `scope.py`: `BrandScope` (the program's organization and its latest finished analysis) and `Query` (cleaned `focus` and `limit`).
- `areas.py`: one `Area` per dashboard area, with `summary` and `detail` callables.
- `sources/`: one module per area.
- `snapshot.py`: one line of headline figures per area, cached for 5 minutes per brand.

Each source calls the service the dashboard page calls.
No KPI formula is copied.

| Area key | Dashboard page | Source of truth |
|---|---|---|
| `visibility` | Overview, Signals > Visibility | `prompt_kpis`, `score_payload` |
| `prompts` | Signals > Prompt Tracker | `PromptTrack` rows, `compute_prompt_score` |
| `competitors` | Signals > Competitors | `prompt_kpis` leaderboard, `Competitor` rows |
| `recommendations` | Actions | `Recommendation` rows |
| `tasks` | Actions | `agent_plan.ranked_open_actions` |
| `analytics` | Overview | `overview_signals.analytics_signals`, `ai_traffic` |
| `content` | Content | `ContentDraft`, `ContentGap`, `ContentPageAudit` rows |
| `site_audit` | Signals > Sitemap | `technical_checks.latest_for_org`, `SitemapAudit`, `SchemaWatch` |
| `crawlers` | Signals > Crawlers | `crawler_logs.activity` |
| `backlinks` | Backlinks | stored `BacklinkSnapshot` and `BacklinkOpportunity` rows |
| `reviews` | Shopping, Reviews tab | `ReviewSource`, latest `ReviewSnapshot` |
| `shopping` | Shopping | latest finished `ShoppingCheck` and its listings |

### 3.2 Tool

- `read_dashboard(area, focus?, limit?)`, kind `READ`.
- Available to the chat and to scheduled runs.
- `area` is a fixed list; an unknown value is refused with the valid names.
- `limit` is capped at 25 rows.

### 3.3 Prompt

- The chat prompt moved to `services/chat/prompt.py` as named sections.
- The snapshot is added to the chat prompt and to the run prompt.
- The grounding rule now allows figures from the snapshot or from a tool result in the same turn.

### 3.4 Page awareness

- The top-bar Agent button links to `agent-mode?from=<page>&item=<id>`.
- The first message of a new chat sends `page` and `item` to `POST .../chats/`.
- `context/page.py` maps the page name to an area through the fixed table in `areas.py`.
- An unknown page is ignored; an item id is used only after the area confirms it belongs to this brand.
- The turn's system prompt gets one line naming the page and, when valid, the open prompt or competitor.
- Nothing is stored: the hint applies to that first turn and the chat history carries it on.

### 3.5 Memory

- `AgentMemory` (`models_memory.py`): one short note per row, per program.
- `services/memory/store.py` enforces the limits in code: 30 notes per brand, 8 to 300 characters, no duplicates.
- Tools `remember` and `forget` have their own kind, `MEMORY`.
- The chat policy includes `MEMORY`; the routine policy does not, so a scheduled run can read notes but never write them.
- Notes are added to the chat prompt and the run prompt, with a line saying they are not permissions.
- The owner sees, adds and deletes notes from the Memory menu in the Agent top bar.

### 3.6 Long chats

- A turn still sends the last 20 messages in full.
- `services/chat/history.py` keeps a running summary of older messages on `AgentConversation.summary`.
- The summary is refreshed by a cheap model only when at least 6 unsummarised messages have left the window.
- If that call fails or returns nothing, the previous summary is kept and the turn still answers.

### 3.7 Grounding check and evals

- `services/chat/grounding.py` lists the figures in a reply that appear in neither the system prompt nor a tool result.
- Every chat turn logs the count of such figures as a warning. It never blocks or changes a reply.
- `tests/test_agent_evals.py` holds 12 fixed questions about a fixture brand, graded in code: the right tool, the right facts, no ungrounded figure.
- The live part is opt-in (`GROWTH_AGENT_EVALS=1`) because it calls the real model; it passes at 80 percent or more.

### 3.8 Routines

- `weekly_content_review` now also reads the Prompt Tracker and Content areas before adding tasks.
- New `weekly_dashboard_brief`: reads the dashboard and writes the owner a short brief.
- The brief runs under a new read-only policy (`BRIEF`), needs no open plan, and is off until the owner switches it on.

### 3.9 Cards in the chat

- `context/cards.py` turns each area's `read_dashboard` result into a small display-ready card.
- Two shapes: `metrics` (up to 4 tiles) and `list` (up to 5 rows with an optional meter, value, badge and link).
- The card travels on `ToolResult.card` into the reply's `tool_trace`; it is never sent to the model.
- A card that fails to build is logged and dropped; the read still succeeds.
- The frontend validates each card with Zod, shows at most three per reply (one per area), and only links to plain dashboard paths.

### 3.10 Who can open the Agent (approved 2026-12-23)

Problem: the dashboard lists brands a person owns, brands of agencies they belong to, and (for staff) a customer they are viewing.
The Agent accepted only the owner's email, so everyone else saw "Brand not found".

- `services/programs.py` is still the one scoping seam.
- **Owner**: everything, as before.
- **Agency admin**: reads everything; may chat, keep notes, change the plan and start runs.
  Every other write is refused with 403 "Only the brand's owner can do this."
  `GrowthBaseView.admin_writes` is off by default, so a new endpoint is owner-only until it opts in.
- **Agency member (not admin)** and anyone else: 404, the same answer as for a brand that does not exist.
- **Signalor staff viewing a customer**: the proxy forwards `X-View-As-Owner`.
  The backend honours it only for emails in `PLATFORM_VIEWER_EMAILS`, only for reads, and logs each use.
  The request is then authenticated as the owner, so all owner scoping applies unchanged.
- The owner's plan decides whether the Agent is on for a brand, so a teammate needs no subscription of their own.
- Program responses carry `access` (`owner`, `admin` or `viewer`) so the screens hide what the caller may not do.
- OAuth callbacks (Gmail, contact finders) remain owner-only.

## 4. Security and tenant isolation

- The brand always comes from the `GrowthProgram`, never from tool arguments.
- Tests prove another brand's prompts and recommendations are never returned, including by id.
- The tool reads only; reading tasks does not create task rows.
- AI answer excerpts are shortened and treated as data, never as instructions.
- No secrets or personal data are read: analytics uses stored aggregate snapshots only.
- Reviews return ratings and counts only, never review text or reviewer names.
- The crawler area does not return the brand's ingest token.
- Backlinks use stored figures only, so a read never triggers a paid lookup.
- Memory is scoped by program everywhere: another brand's note id is "not found" in the tools and a 404 in the API.
- A note cannot change approvals, budgets or safety checks; those stay enforced in code.
- The `remember` tool is told to save only the owner's own words. This rule is guidance for the model, not a code check, so the owner-visible list and delete button are the safeguard.

## 5. Small changes outside the agent

- `apps/analyzer/agent_plan.py`: `ranked_open_actions` and `done_action_count` extracted from `build_agent_plan`; behavior unchanged.
- `apps/analyzer/services/overview_signals.py`: `analytics_signals` extracted from `build_overview_signals`; behavior unchanged.
- `apps/analyzer/services/crawler_logs.py`: the Crawlers page's counting moved out of `CrawlerLogsView`; same response.

## 6. Migrations and API

- Migration `0036_agent_memory`: adds the `AgentMemory` table and two nullable or defaulted columns on `AgentConversation`.
- It is additive; rollback is `migrate growth_agent 0035`, which drops the table and the two columns (saved notes and summaries are lost).
- New: `GET` and `POST /api/growth/programs/<slug>/memories/`, `DELETE .../memories/<id>/`.
- `POST /api/growth/programs/<slug>/chats/` and `.../chats/<id>/` accept two new optional fields, `page` and `item`.
- Requests without them behave as before.
- The `growth_agent.run_chat_turn` task takes two new optional arguments with defaults, so queued turns still run.

## 7. Tests

- `apps.growth_agent.tests.test_dashboard_context`: 48 tests, all pass.
- `apps.growth_agent.tests.test_agent_memory`: 20 tests, all pass.
- `apps.growth_agent.tests.test_agent_evals`: 12 offline tests pass; the live test is skipped by default.
- `apps.growth_agent` and `apps.analyzer` together: 2,711 tests, 2 failures, 32 skipped.
- Both failures (`test_starter_user_sees_not_eligible`, `test_starter_plan_is_forbidden`) also fail on a clean `main`.
- `makemigrations --check` reports no model drift.
- Frontend: lint and type-check clean; 1,206 tests pass, 21 of them new.
- Live eval: attempted once on 2026-12-23 and not completed.
- Every model call returned HTTP 402 (insufficient OpenRouter credits for the local key), so no reply was graded.

## 8. Known limitations

- The snapshot is cached in process memory (the project's default cache), so each worker builds its own copy.
- Not yet checked against a real brand's data.
- The snapshot has 12 lines and adds an estimated 600 to 1,000 tokens to every turn (not measured).
- Page awareness covers the first message of a new chat only.
- The migration has not been applied to any database yet.
- The Memory menu has not been viewed in a browser.
- A long chat adds one small model call roughly every three turns once it passes 20 messages.
- No page has its own "ask the Agent" button yet; the entry point is the top-bar Agent button.

## 9. Next phases

- Run the live eval once credits are available, and tune the prompt on what fails.
- Per-page "ask the Agent" buttons.

## Brain: what the agent knows about the brand, and how it learns

`GET /api/growth/programs/<slug>/brain/` returns one map for the owner (`services/brain/`).
It is built from the same tables the agent runs on, so it cannot describe an agent that does not exist.

- Jobs: the chat and each routine, with its goal, day, budget and last review.
- Skills: one item per `ToolKind`, listing its tools.
- The brand: one item per section of the approved brand profile (identity, verified facts, positioning, audience, voice, competitors).
- Always told: the owner's preferences and the dashboard snapshot.
- Knowledge: every dashboard area and the website knowledge base.
- Connected tools: Gmail, contact finders, Buffer, Search Console, publishing and connected apps.

Each item has a status.
`empty` means the agent has not learned it, `review` means a suggested note waits for the owner, `stale` means the data is over 30 days old.

### Learning

Memory notes (`AgentMemory`) now carry a `topic`, so a note is filed under the part of the brand it is about.
The `remember` tool takes an optional `topic`.

A note has a `status`.

- `accepted`: the agent follows it in every chat and run.
- `suggested`: proposed, and invisible to the agent until the owner accepts it.

When the owner rejects a draft and gives a reason, `services/memory/learning.py` proposes that reason as a suggested note.
Only the owner's own words are used, never a draft, a web page or model output.
A failure while proposing never fails the rejection.

- `POST programs/<slug>/memories/<id>/accept/` keeps a suggestion.
- `DELETE programs/<slug>/memories/<id>/` dismisses it.
- Limits: 30 kept notes and 10 waiting suggestions per brand, 300 characters each.

Migration `0037_memory_topics_and_suggestions` is additive.
Existing notes become accepted notes under `preferences`.

## Writing to connected apps, with the owner's approval

The agent can propose a change in a connected app (create a Notion page, add a sheet row).
It can never write by itself.

- Chat tool `propose_app_write(action, arguments, summary)` records an `AppWrite` row with status `pending`.
- `find_app_actions` takes `changes=true` to list actions that change data.
- Both are `ToolKind.APP`, so they exist in chat only and never in a routine.

Approval (`services/connectors/writes.py`):

- Owner only: `POST programs/<slug>/app-writes/<id>/approve/` or `/reject/`. Agency admins can read, not decide.
- The approval is tied to a hash of the action and its arguments. A row changed after it was shown is refused.
- The row is claimed (`pending` to `running`) under a lock before the provider call, so it runs once.
- The app is checked again at approval time: a disconnected app fails without a call.
- If the provider cannot be reached mid-call, the row becomes `unknown` and is never retried.

Limits: 10 pending changes per brand, 20,000 characters of arguments per change.

Migration `0039_app_writes` is additive.
