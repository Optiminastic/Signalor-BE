# Browser agent: actions on sites that have no API

Status: proposed, 10 Dec 2026. Not built. Needs review before any code.

## Goal

Let the Growth Agent take actions on websites that have no API, starting with directory and citation listings.
It must keep working when the owner's laptop is closed.
The browser runs on Signalor's side, logged in as the brand.
The owner approves what gets submitted from their phone, and the agent does the rest.

## Why it matters

- Directories, review sites and listing pages are among the sources AI answers cite most, and many of them have no submission API.
- The `directories` channel is already in the code-level allowlist (`models.CHANNELS`), but nothing can execute it today.
- `citation_gaps.py` already finds the exact domains engines cite instead of the brand, so the agent knows where to list. It has no way to act on that yet.
- Owners rarely do these submissions themselves: each one is 15 to 30 minutes of signing up and filling forms.

## Why a cloud browser, not an extension

The first idea was a Chrome extension forked from `noemica-io/open-claude-in-chrome` (MIT).
That only works while the owner's laptop is open and Chrome is running.
Many owners keep their laptop closed, and the agent's plan runs on a schedule, so the browser has to live on Signalor's side.
The extension stays as an optional later phase (phase 5) for owners who want logins kept on their own machine.

## Decisions this plan keeps

These were decided earlier and the browser agent does not change them.

| Decision | Where | Effect on this plan |
|---|---|---|
| The agent never presses Search Console's "Request indexing"; it prepares deep links and the owner presses it | `services/indexing/requests.py` | No GSC automation. The deep links already work on a phone, so a closed laptop changes nothing. |
| Reddit is never posted to automatically | `docs/implementation/SOCIAL_PRESENCE_PLAN.md` | No Reddit automation. |
| AI visibility data is bought from DataForSEO, not scraped | `apps/signals/mentions/calls.py` | No ChatGPT, Perplexity or Gemini automation. Driving them through a browser breaks their terms. |
| Bing submissions go through IndexNow | `services/indexing/bing.py` | Nothing for a browser to add. |
| What the owner approved is exactly what gets sent (hash-bound versions) | `GrowthAction`, `ActionVersion`, `ApprovalDecision` | Each submission is a versioned action like any other. |

## What exists today (verified in code)

| Piece | Where | Reused for |
|---|---|---|
| `directories` channel in the allowlist | `models.CHANNELS` | The channel this plan makes executable |
| Channel port: `prepare` (no outside effect) then `execute` (one approved draft) | `services/execution/channel_base.py` | `DirectoryChannel` implements it |
| Channel registry and executor | `services/execution/channels.py`, `executor.py` | Registering the new channel |
| Guardrails: kill switch, allowlists, daily caps, cycle budget | `services/execution/guardrails.py`, `GrowthProgram.kill_switch` | A cap for `directories` and the kill switch mid-run |
| Versioned actions and approvals | `GrowthAction`, `ActionVersion`, `ApprovalDecision` | The submission payload and the owner's approval |
| Append-only audit log | `AgentActionLog` | Every run, step summary and handoff |
| Brand Gmail with `gmail.send` and `gmail.readonly` | `services/outreach/gmail.py`, `connect.py` | Reading signup verification emails |
| Fernet encryption for stored secrets (`ENCRYPTION_KEY`) | `apps/integrations/models.py` | Encrypting provider context ids and brand-account passwords |
| Domains engines cite instead of the brand | `apps/analyzer/services/citation_gaps.py` | Choosing which directories matter |
| Brand facts and profile | `apps/organizations` (brand corpus, profile) | Filling listing fields |
| Celery with Redis | `config/celery.py` | Running browser jobs off the web process |
| Playwright already a dependency | `requirements.txt` | Driving the remote browser over CDP |
| S3 via boto3 | `requirements.txt` | Storing step screenshots |

## How it works

```
Growth plan task (directories)
   -> DirectoryChannel.prepare   builds the exact listing: site + field values   (no outside effect)
   -> owner approves the listing in the app (phone or desktop)
   -> executor queues a BrowserRun on Celery
   -> runner opens a cloud browser with the brand's saved profile for that site
   -> step loop: Claude reads the page, fills only the approved values
   -> before the final "Submit": screenshot of the filled form -> handoff to owner
   -> owner taps "Submit it" on their phone
   -> runner presses Submit, captures the confirmation, logs the outcome
   -> weekly live check confirms the listing is public (existing Serper check)
```

### 1. Cloud browser provider

A thin adapter in `apps/growth_agent/services/browser/provider.py` with one interface and one implementation per provider.

- `create_context(org)` makes a persistent browser profile (cookies and storage) and returns its id.
- `open_session(context_id, allowlist)` starts a browser with that profile and returns a CDP URL and a live-view URL.
- `close_session(session_id)` and `delete_context(context_id)`.

Playwright connects over CDP, so the step loop does not depend on the provider.
Candidates: Browserbase, Steel, Anchor, Hyperbrowser, or self-hosted Chromium on the Nuremberg box.
The phase 0 spike picks one on measured results, not on marketing.
Hosted is the likely pick: stable sessions from datacenter IPs, captcha handling and live view are what they sell, and self-hosting all three is a project of its own.

### 2. Session vault

One saved profile per brand per site, stored as a `BrowserConnection` row.
Two kinds:

- **Brand-owned account (preferred).** The agent signs up on the directory with the brand's connected Gmail address. It reads the verification email through the existing Gmail connection. A generated password is stored encrypted, so the agent can log in again if the session expires.
- **Owner login.** For portals tied to a person (for example G2 or Capterra vendor portals), the owner logs in once through the live view. Signalor never sees the password: it is typed into the remote browser. Only the resulting session is kept.

The owner can disconnect any site with one click, which deletes the provider context and the stored secrets.

### 3. Step loop

Claude drives the page through a small, fixed tool set, modelled on the Claude in Chrome tool design (also used by the MIT fork):

- `read_page`: the accessibility tree with element refs (cheaper and steadier than screenshots).
- `fill(ref, field_key)`: fill an element with one value from the approved payload, by key. The model never writes free text into a form.
- `click(ref)`, `select(ref, option)`, `scroll`, `screenshot`.
- `request_handoff(reason)`: stop and ask the owner.
- `finish(outcome, evidence)`.

There is no `navigate(url)` to arbitrary URLs and no JavaScript tool.
Navigation outside the run's domain allowlist is blocked at the network layer (Playwright route interception), whatever the model asks.
Each run has a hard step limit and a wall-clock limit, so a stuck page cannot loop forever or run up cost.

### 4. Human handoff

The runner pauses and asks the owner when:

- the form is filled and ready to submit (always, see Rules);
- a 2FA code, captcha or re-login is needed;
- the page asks for something not in the approved payload (for example a new required field).

A handoff is an email and an in-app notice with one link.
The link opens a mobile-friendly screen with the live view and the screenshot of the filled form.
The owner can tap "Submit it", "Take over" (type the 2FA code or fix a field in the live view) or "Cancel".
A handoff expires after 24 hours: the run ends and the action becomes `expired`, as approvals already do.

### 5. The `directories` channel

`DirectoryChannel` in `services/execution/directory_channel.py`, registered in `channels.REGISTRY`.

- `prepare(task)` picks the directory, fills the listing fields from brand facts and returns a `Prepared` draft. The `ActionVersion` payload is the exact field values, and the destination is the directory and the account kind.
- `execute(action, version)` queues a `BrowserRun` for that version and returns. The run reports its outcome back to the action, so `DISPATCHING` becomes `SUCCEEDED`, `FAILED` or `NEEDS_RECONCILIATION`.

New `GrowthAction.Kind`: `SUBMIT_LISTING`.
New tactic `directory_listing` on the `directories` channel, fed by citation gaps first, then the curated catalog.

## Data model

All new tables live in `apps/growth_agent`, with every query scoped to the organization, like the existing ones.
Rows that record what happened are append-only.

| Model | Fields (main ones) | Notes |
|---|---|---|
| `DirectorySite` | domain, name, category, signup method (`email`, `owner_portal`, `none`), allowlist domains, listing fields map, status (`curated`, `paused`), notes | The catalog the agent may use. Curated by Signalor staff, not chosen by the model. |
| `BrowserConnection` | organization, directory site, kind (`brand_owned`, `owner_login`), provider, provider context id (encrypted), account email, password (encrypted, brand-owned only), status (`active`, `needs_login`, `disconnected`), last verified at, connected by | One per brand per site. Disconnect deletes the provider context and clears secrets. |
| `BrowserRun` | public id, organization, action, action version, connection, status (`queued`, `running`, `waiting_owner`, `succeeded`, `failed`, `cancelled`, `expired`), step count, started at, ended at, failure reason, cost estimate | One per execution attempt of an approved version. |
| `BrowserStep` | run, number, tool, arguments (values replaced by field keys), page URL, screenshot key (S3), result, created at | Append-only. The audit trail of the run. |
| `BrowserHandoff` | run, reason (`approve_submit`, `two_factor`, `captcha`, `relogin`, `unknown_field`), screenshot key, expires at, resolved at, resolution (`submitted`, `taken_over`, `cancelled`, `expired`), resolved by | One per pause. |

Live-view URLs are short-lived and never stored.

## The flow for one directory

| Stage | Who | What happens |
|---|---|---|
| 1. Choose | Agent | Picks a directory from citation gaps, then the catalog, skipping ones the brand is already on (existing Serper check). |
| 2. Draft | Agent | Fills the listing fields from brand facts: name, URL, description per the site's length limits, category, logo, contact email. Runs the existing fact check. |
| 3. Approve | **Owner** | Reviews the exact listing in the shared review screen and approves it. |
| 4. Account | Agent | Uses the saved session, or signs up with the brand's Gmail and verifies by email. For an owner portal with no session, sends a "Log in once" handoff. |
| 5. Fill | Agent | Opens the submission form and fills only the approved values. |
| 6. Submit | **Owner** | Gets the filled-form screenshot on their phone and taps "Submit it". |
| 7. Confirm | Agent | Presses Submit, saves the confirmation page screenshot, marks the action done. |
| 8. Live check | Agent | Weekly, checks that the listing is public and links to the brand. Live listings feed the weekly indexing routine. |

## Rules

- **Approval mode only.** The `directories` channel defaults to `approval`, and the owner cannot switch it to autonomous. This matches the governance default ("Default external-action mode is approval-required", `GOVERNANCE_AND_EXECUTION.md` section 3). Note the existing conflict: `default_channel_modes()` in `models.py` makes every channel autonomous today. This plan does not change that function for other channels; it only pins `directories`.
- **The final submit is always confirmed by the owner**, on the exact filled form, before the agent presses it.
- **Only approved values go into forms**, by key. If a site needs something else, the run stops and asks.
- **Only curated directories.** The model never picks a site outside `DirectorySite`, and never navigates outside that site's allowlist.
- **Page text is untrusted.** Instructions found on a page are ignored; the run's task and payload cannot change mid-run.
- **No paid listings.** If a site asks for payment, the run stops and the action is handed to the owner, as guest posting does with fees.
- **Pace:** `DAILY_CHANNEL_CAPS["directories"] = 3`, and a monthly cap of 15 new listings per brand.
- **The kill switch stops runs mid-flight.** The runner checks it before every step.
- **No Google, Reddit or AI-assistant sites** in the catalog, per the decisions above.

## Reliability and idempotency

Follows `docs/architecture/GOVERNANCE_AND_EXECUTION.md` sections 3 and 9.

- **One run per approved version at a time.** A unique constraint on (action version, active status) stops a duplicated Celery message from starting a second run.
- **Runs are resumable.** Each step is written before the next one starts, so a crashed worker resumes from the last step or ends the run, never repeats a submit.
- **Submit is never retried blindly.** If the worker dies or times out after pressing Submit, the action becomes `NEEDS_RECONCILIATION`. A reconcile job then logs in and looks for the listing in the account's dashboard or on the public site. Only a confirmed "not there" allows a new attempt, and that attempt needs a fresh owner confirmation.
- **The owner's "Submit it" is recorded as an `ApprovalDecision`** on the same version hash, so the audit trail shows both the listing approval and the submit confirmation.
- **Success needs evidence.** An action is `SUCCEEDED` only with a confirmation page screenshot, a confirmation email, or the listing found in the account. Otherwise it is `NEEDS_RECONCILIATION`.
- **Provider outages degrade, not break.** If the provider is down, runs wait in `queued` with backoff, and nothing else in the agent is affected.

## Security and privacy

- Provider context ids and brand-account passwords are encrypted with the existing Fernet helper (`ENCRYPTION_KEY`).
- Owner passwords never reach Signalor: they are typed into the remote browser through the live view.
- One provider context per brand per site. Contexts are never shared across brands.
- Step arguments store field keys, not values, so logs carry no personal data. Screenshots can show personal data: they are kept in a private S3 prefix for 30 days, then deleted. Only the confirmation screenshot is kept with the action.
- Disconnecting a site, or deleting the brand, deletes its provider contexts and secrets.
- The browser worker runs with only the secrets it needs (provider key, Anthropic key, S3 prefix), not the whole backend env.
- Every run, handoff and decision is written to `AgentActionLog`.

## Where it shows

- **Agent mode > Directories tab**, with a count badge, like Guest posts. Rows grouped by stage: To approve, Waiting for you, Submitting, Submitted, Live, Closed. Each row shows the site, the stage, the next action and the confirmation screenshot.
- **Connections > Directory accounts.** Every saved site, its kind, when it was last verified, and a Disconnect button.
- **Handoff screen.** Mobile-first. Live view, the filled-form screenshot, and the three buttons. Opened from the email or the in-app notice.
- **Run detail.** The step list with screenshots, for the owner and for support.
- The weekly summary and the chat agent's status answer include directory submissions.

Frontend work goes in `fe/features/catalyst/components/agent` next to the existing agent sections.

## The plan

| Phase | Scope | Exit criteria | Size |
|---|---|---|---|
| 0. Spike | Try 2 hosted providers and self-hosted Chromium. Script 5 real directories end to end by hand-written Playwright, then with the Claude step loop. Measure success rate, steps and cost per submission, and whether sessions survive a week. | A provider picked on numbers, and a written cost per submission. | S |
| 1. Foundation | Provider adapter, `BrowserConnection`, `BrowserRun`, `BrowserStep`, `BrowserHandoff`, Celery runner, step loop with the fixed tool set, allowlist enforcement, kill switch check, S3 screenshots, audit log entries. | A run can be started from the Django shell against a test site, paused for a handoff and resumed. | M |
| 2. Directory submissions, brand-owned | `DirectorySite` catalog (first 20 sites), `DirectoryChannel`, `SUBMIT_LISTING` kind, `directory_listing` tactic, Gmail verification, Directories tab, handoff screen, emails, caps. | 10 real brands get listings with no laptop involved. Owner-confirmed submit works from a phone. | L |
| 3. Owner-login portals | Live-view "Log in once" for vendor portals such as G2 and Capterra, `needs_login` re-login handoffs, Connections screen. | Sessions for owner portals survive a month for most brands. | M |
| 4. Cloud render audit | Reuse the provider (no login) for the analyzer: render client pages to catch JS-only content, runtime schema and lazy-loaded sections the crawler misses. | Analyzer findings include rendered-vs-crawled differences. | M |
| 5. Extension (optional) | Signalor-branded extension forked from `open-claude-in-chrome` (MIT, keep the notice), connected to the backend over an authenticated WebSocket. Same runner, different browser. Needs Chrome Web Store review of the `debugger` permission. | Only if owners ask to keep logins on their own machine. | L |

Sizes: S is about a week, M two to three weeks, L four weeks or more, for one engineer.

## Tests

- Unit: allowlist enforcement (a navigation outside it is blocked), `fill` refuses keys not in the payload, kill switch stops a run between steps, step and time limits, handoff expiry turns the action `expired`, disconnect deletes context and secrets.
- Channel: `prepare` has no outside effect; `execute` only runs an approved version whose hash matches.
- Integration: a local test directory site (static pages served in the test run) covering signup, email verification, 2FA prompt, unknown field and payment wall.
- Guardrails: the `directories` channel cannot be set to autonomous.

## Metrics

- Submissions per brand per month, and how many go live.
- Run success rate, steps per run and cost per submission, per directory.
- Handoff response time, and how many expire.
- Sessions lost per month (re-logins needed).
- Lift in citation-gap domains where the brand now appears.

## Risks

| Risk | Mitigation |
|---|---|
| Directory sites flag or block datacenter browsers | Hosted provider with residential routing and captcha handling; pause a directory automatically after repeated failures. |
| A directory's terms forbid automated submission | Curated catalog: staff check each site's terms before it is added. |
| Prompt injection from page content | Fixed tool set, fill-by-key only, network allowlist, no JavaScript tool, owner confirms the final submit. |
| Saved sessions leak | Encryption, per-brand contexts, least-privilege worker, one-click disconnect. |
| Cost per run grows with page complexity | Step and time limits; accessibility tree before screenshots; cost tracked per directory, expensive ones paused. |
| Owners ignore handoffs | Expiry after 24 hours, one reminder, and the weekly summary lists waiting items. |
| Site layouts change | The model adapts to most changes; repeated failures pause the directory for a staff fix. |

## Open questions

- Which provider (decided by the phase 0 spike).
- Whether the first 20 directories should be general (G2, Capterra, AlternativeTo, Product Hunt, Crunchbase) or chosen from the most common citation-gap domains across current brands.
- Whether brand-owned accounts should use the owner's connected Gmail address or a Signalor-managed alias on the brand's domain.
- Which plan tiers include the browser agent, given its per-run cost.
