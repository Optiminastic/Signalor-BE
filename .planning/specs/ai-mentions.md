# Spec: Signals - AI mentions (DataForSEO AI Optimization API)

**Created**: 2026-11-30
**Status**: approved (user: "ok", 2026-11-30): Signals placement, market from the site, $10/day cap
**Author**: Arkit Karmokar
**Epic**: signals

---

## Problem

Signalor's prompt tracking only knows the prompts we chose to ask.
It can't say which questions real people ask ChatGPT and Google's AI Overviews about the brand's space, how much demand those questions have, or where competitors get named instead of the brand.
The user asked for this in Signals: "what prompt user has and how its performance".

## Goal

Signals → **AI mentions** shows, for the brand and its tracked competitors:
- how often each gets mentioned in AI answers, and the AI search volume behind those mentions;
- the real questions that mention the brand: the question, the platform, its volume, the sources cited;
- **gap questions**: questions where competitors get mentioned and the brand doesn't, biggest demand first;
- a "Track this question" button that adds a question to prompt tracking.

## User stories

- As a brand owner, I want to see which real AI questions mention my brand, so I know where I'm already visible.
- As a brand owner, I want to see questions where competitors appear and I don't, so I know what content to create next.
- As an agency, I want mention share against competitors over time, so I can report progress.

## Data source (DataForSEO docs read 2026-11-30)

- **`/v3/ai_optimization/llm_mentions/target_metrics/live/`:** totals (`mentions`, `ai_search_volume`), broken down by `platform` and by cited `sources_domain`, for one target.
- **`/v3/ai_optimization/llm_mentions/search_mentions/live/`:** the questions themselves. Each item has `platform`, `question`, `answer`, `sources[]`, `ai_search_volume` and `monthly_searches`. Targets take `search_filter: include | exclude`, which is how gap questions are found (include competitors, exclude the brand).
- **Platforms and limits:**
  - `chat_gpt` covers **US English only**;
  - `google` (AI Overviews) follows the location given.
- **Calls:** Live only, one task per call, through the existing client (`apps/integrations/services/dataforseo.py`, Basic auth from env).
- **Price:** the sample responses show about **$0.10 per call**. That figure isn't from a rate card and must be confirmed on the pricing page before release.
- **Not covered:** LLM Responses (sending our own prompts to the models). Prompt tracking already does that.

## Requirements

### Must have

- **One refresh per brand per week.** Shapes confirmed against the DataForSEO sandbox on 2026-11-30.
  - **US brands: 3 calls** (about $0.30 at the sample price). Omitting `platform` returns ChatGPT and Google together:
    - `multi_target_metrics` for the brand plus up to 4 competitors, as `targets: [{key, target: [...]}]` (2 to 10 targets);
    - `search_mentions` for the brand domain: top 100 questions by AI search volume;
    - `search_mentions` for the gap: competitor domains included, brand domain excluded, top 100.
  - **Non-US brands: 6 calls.** The same 3 for ChatGPT at the US location (the only market ChatGPT covers), plus the same 3 for Google AI Overviews in the brand's market.
  - **No competitors:** `target_metrics` for the brand alone, and no gap call.
  - **One attempt per call** (`max_retries=0`) with a 150-second timeout: every retry is billed. Failed calls are retried by the next refresh.
- **Market:** Google AI Overviews use the brand's market. It defaults to the country of the site (ccTLD or currency, else US) and can be changed in settings. ChatGPT numbers are labelled "US English".
- **Storage:**
  - `AiMentionSnapshot`: org, market, fetched_at, totals per platform, competitor totals, cost_usd, error;
  - `AiMentionQuestion`: snapshot, kind (`brand` | `gap`), platform, question, ai_search_volume, answer excerpt (at most 600 characters, plain text), up to 10 sources (domain, url, title), brand_cited, competitors named.
  - Old snapshots are kept for the trend; question rows older than 12 weeks are pruned.
- **Endpoints**, scoped like every run endpoint:
  - `GET runs/s/<slug>/ai-mentions/`: the latest snapshot plus up to 12 weekly totals for the trend.
  - `POST runs/s/<slug>/ai-mentions/refresh/`: at most once per 24 hours per brand (429 otherwise), with the expensive throttle.
  - "Track this question" uses the existing custom-prompt endpoint (to be confirmed in the plan).
- **Cost guard:**
  - a `run_ai_mentions` command, scheduled weekly;
  - an `AI_MENTIONS_DAILY_BUDGET_USD` setting that stops refreshes for the day once spend reaches it;
  - each call's real `cost` from the response is stored.
- **Frontend, Signals → AI mentions:**
  - a strip: brand mentions, AI search volume, mention share vs competitors, and the change from last week;
  - a competitor share bar using the same colours as elsewhere;
  - tabs for "Questions you're in" and "Gaps", each a table of question, platform, volume, sources and an action;
  - a drawer with the answer excerpt and cited sources.
  - If DataForSEO isn't configured, the page says so plainly.

### Nice to have

- Gap questions feed Plan as suggested Content deliverables.
- The top cited domains in the brand's space feed the backlink targets.

### Out of scope

- LLM Responses, the LLM Scraper, and Claude, Gemini or Perplexity mentions (not available in LLM Mentions).
- Google AI Mode (that's the SERP API, a separate spec).
- Google Shopping and Reviews (next specs).

## Edge cases

- **DataForSEO not configured, or the subscription lacks AI Optimization:** an empty state saying so. The page never shows 0 as if it were measured.
- **A brand with no mentions:** say "No AI answers mention you yet" and still show gaps.
- **A brand with no competitors:** skip the gap and share calls (saving 2 calls) and say why.
- **Non-US markets:** ChatGPT data is still US English and labelled that way.
- **A partial failure:** store whatever succeeded and record the error. The next refresh retries.
- **Daily budget reached:** the refresh is refused with a clear message.
- **Answer text is third-party content:** render it as plain text only, never HTML or markdown, to avoid XSS.
- **Another brand's slug:** 404.

## Testing criteria

- Response parsing from recorded DataForSEO payloads (`target_metrics`, `search_mentions`). No network in tests.
- Gap request building (include and exclude), the competitor cap, and skipping when there are no competitors.
- The 24-hour limit, the daily budget, the "not configured" path and partial failure.
- Endpoints: scoping, the latest snapshot plus trend, 429.
- Frontend: render tests for the strip, both tables and the empty states.
- One manual sandbox call to confirm field names before wiring them up, since the docs were partly summarised.

## Dependencies

- DataForSEO credentials with AI Optimization enabled on the account.
- The existing `Competitor` rows on the brand's latest analysis.
- A weekly scheduler entry for `run_ai_mentions`.
