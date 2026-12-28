"""
Unified LLM client using OpenRouter.

Two distinct model sets live here, and conflating them is a bug:

* ``MODELS`` — **internal workers.** They summarise crawled pages, pick
  competitors, draft copy. Chosen for cost; they never need world knowledge,
  because whatever they reason about is already in the prompt.
* ``ANSWER_ENGINES`` — **answer-engine simulation.** Used by prompt tracking,
  rank tracking and visibility probes to reproduce what a real user sees when
  they ask ChatGPT or Gemini something. These run with web search on.

Falls back to direct Gemini API if no OpenRouter key (internal work only —
answer-engine simulation requires OpenRouter for web search).
"""

import contextlib
import contextvars
import logging
import os
import random
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from concurrent.futures import TimeoutError as FuturesTimeout

import requests

logger = logging.getLogger("apps")

OPENROUTER_API_URL = "https://openrouter.ai/api/v1/chat/completions"

DEFAULT_TIMEOUT_SEC = 30
# A web-search call does retrieval before generation, so it needs a longer budget
# than a plain completion. Measured runs land well inside this.
WEB_SEARCH_TIMEOUT_SEC = 120
# Ceiling for a web-search call made while an HTTP request waits on it. The 120s
# budget above suits a queued Celery run, but on a request thread it outlives the
# gunicorn worker timeout and every proxy in front of it - the user gets a 504
# and the worker is still blocked. Better to give up first and report it.
INTERACTIVE_TIMEOUT_SEC = 25

# Default models.
# OpenRouter model IDs change over time: "google/gemini-2.0-flash-001" and then
# "google/gemini-2.5-flash" were delisted (HTTP 404 "no provider serves this
# model"), so we route to 3.8-flash. Override via OPENROUTER_GEMINI_MODEL if it's
# delisted again. Still used where Gemini's own answer matters (the Gemini
# answer engine, rotation); general cheap work runs on Claude Haiku (see TIERS).
GEMINI_MODEL = os.getenv("OPENROUTER_GEMINI_MODEL", "google/gemini-3.8-flash")
# Claude Opus — used for high-quality generation (blog idea/title/content). Routed
# through OpenRouter like every other provider (no direct Anthropic SDK). The id is
# hardcoded so it works out of the box; if this ever stops working on your
# OpenRouter account, set OPENROUTER_OPUS_MODEL in the env and that value is used
# instead.
_OPUS_MODEL_DEFAULT = "anthropic/claude-opus-4.1"
OPUS_MODEL = os.getenv("OPENROUTER_OPUS_MODEL", "").strip() or _OPUS_MODEL_DEFAULT
# Claude Sonnet — routed through OpenRouter. Override via OPENROUTER_SONNET_MODEL.
SONNET_MODEL = os.getenv("OPENROUTER_SONNET_MODEL", "anthropic/claude-sonnet-4.5")
# Claude Haiku — the fast "claude" engine for Prompt Track and the cheap and
# medium tiers. ``claude-3.5-haiku`` was retired on OpenRouter; ``claude-haiku-5.5``
# is current, and cheaper than 4.5 was. Override via OPENROUTER_HAIKU_MODEL.
HAIKU_MODEL = os.getenv("OPENROUTER_HAIKU_MODEL", "").strip() or "anthropic/claude-haiku-5.5"
# Answer-engine additions for prompt tracking — all served through the same
# OpenRouter key. Ids are env-overridable like the Claude/Gemini ones above.
DEEPSEEK_MODEL = os.getenv("OPENROUTER_DEEPSEEK_MODEL", "deepseek/deepseek-chat")
# DeepSeek V4 Flash — an internal *worker* model, deliberately a separate
# constant from DEEPSEEK_MODEL above. That one also backs the "DeepSeek" answer
# engine (see ENGINES), which measures what DeepSeek actually tells a buyer
# about a brand; repointing it to chase a cheaper worker would silently change
# a customer-facing measurement. This id is ~3x cheaper than deepseek-chat,
# supports tool calling, and is what the GitHub fix agent runs on.
# Override via OPENROUTER_DEEPSEEK_V4_MODEL.
DEEPSEEK_V4_MODEL = os.getenv("OPENROUTER_DEEPSEEK_V4_MODEL", "deepseek/deepseek-v4-flash-0731")
# ``x-ai/grok-3-mini`` was deprecated by xAI and now 404s on OpenRouter. Because
# ``_retry_with_next`` silently falls through to another vendor's model, every
# "Grok" answer was really an OpenAI answer wearing a Grok label. Keep this id
# current; override via OPENROUTER_GROK_MODEL.
GROK_MODEL = os.getenv("OPENROUTER_GROK_MODEL", "x-ai/grok-4.5")
LLAMA_MODEL = os.getenv("OPENROUTER_LLAMA_MODEL", "meta-llama/llama-3.3-70b-instruct")
# Kimi K2 (Moonshot) — a strong-but-cheap code/reasoning model, candidate for the
# GitHub fix agent and blog generation to cut cost vs Sonnet/Opus. Served through
# the same OpenRouter key; override the id via OPENROUTER_KIMI_MODEL. Additive:
# nothing routes here until a call site opts in (preferred_provider="kimi" or via
# the model_routing table). Verify the exact id on OpenRouter before promoting.
KIMI_MODEL = os.getenv("OPENROUTER_KIMI_MODEL", "moonshotai/kimi-k2")

MODELS = {
    "gpt": "openai/gpt-4o-mini",
    "claude": HAIKU_MODEL,
    "opus": OPUS_MODEL,
    "gemini": GEMINI_MODEL,
    "perplexity": "perplexity/sonar",
    "sonnet": SONNET_MODEL,
    "deepseek": DEEPSEEK_MODEL,
    "deepseek-v4": DEEPSEEK_V4_MODEL,
    "grok": GROK_MODEL,
    "llama": LLAMA_MODEL,
    "kimi": KIMI_MODEL,
}

# When a call fails, try at most this many other models, and only cheap ones: the
# old fallback walked every model above (10 extra calls, Opus and Sonnet included)
# for one failed request.
FALLBACK_MODELS = (MODELS["gpt"], GEMINI_MODEL, HAIKU_MODEL, DEEPSEEK_MODEL)
MAX_FALLBACKS = 2
# Account problems (bad key, out of credits, forbidden) fail every model on the same
# OpenRouter account, so trying others only multiplies the failed calls.
ACCOUNT_ERRORS = frozenset({401, 402, 403})
OUT_OF_CREDIT = 402
_ACCOUNT_FLAG_KEY = "llm:account-problem"
_ACCOUNT_FLAG_SECONDS = 300


def _flag_account_problem(status: int) -> None:
    """Remember for a few minutes (shared cache) that the AI account refused calls, so callers can say why."""
    try:
        from django.core.cache import cache

        cache.set(_ACCOUNT_FLAG_KEY, status, _ACCOUNT_FLAG_SECONDS)
    except Exception:  # noqa: BLE001 - a missing cache must never break an AI call
        logger.debug("could not flag the AI account problem", exc_info=True)


def account_problem() -> int | None:
    """The HTTP status of an AI-account refusal in the last few minutes (402 = out of credit), or None."""
    try:
        from django.core.cache import cache

        value = cache.get(_ACCOUNT_FLAG_KEY)
    except Exception:  # noqa: BLE001
        return None
    return value if isinstance(value, int) else None


RATE_LIMITED = 429
MAX_RATE_LIMIT_WAIT_SEC = 5


def _retry_after_seconds(resp) -> float:
    """The provider's Retry-After, capped so a worker slot is never held for long."""
    try:
        wait = float(resp.headers.get("Retry-After", "1"))
    except (TypeError, ValueError):
        wait = 1.0
    return max(0.0, min(wait, MAX_RATE_LIMIT_WAIT_SEC))


MODEL_LABELS = {
    "openai/gpt-4o-mini": "GPT-4o Mini",
    HAIKU_MODEL: "Claude Haiku 4.5",
    OPUS_MODEL: "Claude Opus",
    GEMINI_MODEL: "Gemini 2.5 Flash",
    "perplexity/sonar": "Perplexity Sonar",
    SONNET_MODEL: "Claude Sonnet 4.5",
    "gemini-direct": "Gemini (Direct)",
    DEEPSEEK_MODEL: "DeepSeek",
    DEEPSEEK_V4_MODEL: "DeepSeek V4 Flash",
    GROK_MODEL: "Grok",
    LLAMA_MODEL: "Meta Llama",
    KIMI_MODEL: "Kimi K2",
    # Answer-engine models that differ from the internal worker set.
    "openai/gpt-4.1-mini": "GPT-4.1 Mini (search)",
}


# ── Answer-engine simulation ──────────────────────────────────────────────
# The models above are *internal workers*: they summarise crawled pages, pick
# competitors, draft copy. They are chosen for cost, and they never need to know
# anything about the world.
#
# Prompt tracking is the opposite job. It has to reproduce what a real person
# sees when they ask ChatGPT or Gemini a question, and real people get web
# search. Firing a base model instead measures whether the brand was famous
# before that model's training cutoff, which is a different question and almost
# always answers "no" — that is why every engine used to report "not a widely
# recognized term" for any brand younger than the cutoff.
#
# ``search`` selects how the model reaches the web (OpenRouter web plugin):
#   "native" -> the provider's own search. Cheapest and highest fidelity, but
#               only some models support it (others 400 with a clear message).
#   "exa"    -> OpenRouter's Exa plugin, for models with no native search.
#   None     -> the model already searches on its own (Perplexity Sonar).
#
# Each entry is env-overridable so an engine can be repointed or have its search
# turned off (set the *_SEARCH var to "none") without a code change.
def _engine(nickname: str, model: str, search: str | None) -> dict:
    configured = os.getenv(f"ANSWER_ENGINE_{nickname.upper()}_SEARCH", "").strip().lower()
    if configured:
        search = None if configured == "none" else configured
    return {
        "model": os.getenv(f"ANSWER_ENGINE_{nickname.upper()}_MODEL", "").strip() or model,
        "search": search,
    }


# Native search is not automatically the cheaper option, and the difference is
# not small. Measured on the same question, one call each:
#
#   grok-4.5   native  54,424 in  $0.1343  4 citations
#   grok-4.5   exa      2,342 in  $0.0152  5 citations   <- cheaper AND better
#   haiku-4.5  native  10,272 in  $0.0231  8 citations
#   haiku-4.5  exa      1,875 in  $0.0095  5 citations
#
# xAI's native search injects its whole result set into the prompt. On a 10-prompt
# run that was $1.82 of a $2.76 total - 66% of the bill for one engine - for fewer
# citations than the cheap path. Anthropic's native search is the opposite trade:
# dearer, but 60% more citations, which is worth paying for in a product whose
# output is citation share. Per-engine, measured, not a blanket rule.
ANSWER_ENGINES = {
    # gpt-4o-mini has no native search and a 2023 cutoff, so it had to go. Its
    # replacement must NOT be a reasoning model: gpt-5-mini spends the whole
    # token budget thinking and returns content=None with finish_reason
    # "length", i.e. an empty answer that also costs more. Measured on one
    # question with native search:
    #
    #   gpt-5-mini  (2048 tok)  content=None    1728 reasoning tok  $0.0698  0 citations
    #   gpt-4.1-mini(1024 tok)  content=2928ch     0 reasoning tok  $0.0143  8 citations
    #
    # Cheaper, actually answers, and cites more. It is also the closer analogue
    # of what a real ChatGPT user is served.
    "gpt": _engine("gpt", "openai/gpt-4.1-mini", "native"),
    "claude": _engine("claude", HAIKU_MODEL, "native"),
    # Gemini rejects engine="native" on OpenRouter; Exa is the supported route.
    "gemini": _engine("gemini", GEMINI_MODEL, "exa"),
    "perplexity": _engine("perplexity", "perplexity/sonar", None),
    # Exa, not native — see the note above.
    "grok": _engine("grok", GROK_MODEL, "exa"),
    "deepseek": _engine("deepseek", DEEPSEEK_MODEL, "exa"),
    "llama": _engine("llama", LLAMA_MODEL, "exa"),
}

# The engines asked when a caller names none: the four Signalor tracks for every prompt
# (analyzer AI_ENGINES). The others stay configured but are not used by default.
TRACKED_ENGINES = ("gpt", "claude", "gemini", "perplexity")

# Default rotation order
MODEL_ORDER = ["gemini", "gpt", "claude"]

# Model tiers (Cheap / Medium / Strong). Values are MODELS nicknames, so tiers
# reuse the same model-id + OPENROUTER_*_MODEL env plumbing (one source of truth).
# Opus is intentionally not a tier default -- reach it via preferred_provider="opus".
TIERS = {
    "cheap": os.getenv("LLM_TIER_CHEAP", "claude"),  # anthropic/claude-haiku-5.5
    "medium": os.getenv("LLM_TIER_MEDIUM", "claude"),  # anthropic/claude-haiku-5.5
    "strong": os.getenv("LLM_TIER_STRONG", "sonnet"),  # anthropic/claude-sonnet-4.5
}

_call_counter = 0

# Cache availability check so we don't re-check every call
_availability_cache = None

# ── Thread-safe log collector ─────────────────────────────────────────────
# Uses a global list protected by a lock so worker threads (ThreadPoolExecutor)
# can also append logs during parallel LLM calls.

_log_lock = threading.Lock()
_collected_logs: list[dict] | None = None

# ── Cost scopes ───────────────────────────────────────────────────────────
# ``_collected_logs`` is a single process-global list, which is fine for the one
# analysis a worker is running but cannot meter work that happens *outside* that
# window - most importantly the competitive-prompt fire, which is dispatched to a
# daemon thread after the run has already been finalized and its logs drained.
# Those calls used to land on a ``None`` log and never reach ``llm_cost_usd`` or
# the spend window the budget fuse reads.
#
# A cost scope is an independent accumulator. It is held in a ContextVar so
# concurrent analyses on one worker cannot bleed into each other, and
# ``propagate()`` copies the context into pool workers, which do NOT inherit it
# on their own.
_cost_scopes: contextvars.ContextVar[tuple[dict, ...]] = contextvars.ContextVar("llm_cost_scopes", default=())


@contextlib.contextmanager
def cost_scope():
    """Accumulate the exact USD cost of every LLM call made inside this block.

    Yields a dict that fills in as calls complete::

        with cost_scope() as spend:
            ...
        spend["cost"]  # USD actually billed

    Nests safely: an inner scope does not steal from an outer one, both receive
    every call made within the inner block.
    """
    scope = {"cost": 0.0, "calls": 0}
    token = _cost_scopes.set((*_cost_scopes.get(), scope))
    try:
        yield scope
    finally:
        _cost_scopes.reset(token)


def _record_scope_cost(usage: dict | None) -> None:
    cost = float((usage or {}).get("cost", 0.0) or 0.0)
    for scope in _cost_scopes.get():
        scope["cost"] += cost
        scope["calls"] += 1


def propagate(fn):
    """Wrap ``fn`` so it runs with the caller's context inside a pool worker.

    ``ThreadPoolExecutor`` does not copy contextvars to its workers, so without
    this a threaded fan-out loses both the cost scope and the Langfuse run
    identity, and files its calls under whatever run happened to touch the
    globals last.
    """
    ctx = contextvars.copy_context()

    def _run(*args, **kwargs):
        return ctx.run(fn, *args, **kwargs)

    return _run


def start_log_collection():
    """Start collecting LLM logs (thread-safe, works across ThreadPoolExecutor)."""
    global _collected_logs
    with _log_lock:
        _collected_logs = []


def get_collected_logs() -> list[dict]:
    """Get all collected LLM logs and clear."""
    global _collected_logs
    with _log_lock:
        logs = _collected_logs or []
        _collected_logs = None
        return logs


def summarize_llm_logs(logs: list[dict]) -> dict:
    """Roll a run's ``llm_logs`` into a cost/latency report.

    Answers, without opening the OpenRouter dashboard: what did this run cost,
    where did the money go, and which call was slow. ``by_purpose`` and
    ``by_model`` are sorted most-expensive first, because in practice one line
    item dominates and that is the one worth acting on.
    """
    from collections import defaultdict

    def _bucket():
        return {"calls": 0, "cost": 0.0, "in": 0, "out": 0, "cached": 0, "ms": 0}

    by_purpose: dict[str, dict] = defaultdict(_bucket)
    by_model: dict[str, dict] = defaultdict(_bucket)
    total = _bucket()
    errors = 0

    for entry in logs or []:
        usage = entry.get("usage") or {}
        cost = float(usage.get("cost", 0.0) or 0.0)
        # Strip the per-engine "[gpt]" suffix so all engines of one job group up.
        purpose = (entry.get("purpose") or "unknown").split(" [")[0]
        for bucket in (by_purpose[purpose], by_model[entry.get("model") or "unknown"], total):
            bucket["calls"] += 1
            bucket["cost"] += cost
            bucket["in"] += int(usage.get("prompt_tokens", 0) or 0)
            bucket["out"] += int(usage.get("completion_tokens", 0) or 0)
            bucket["cached"] += int(usage.get("cached_tokens", 0) or 0)
            bucket["ms"] += int(entry.get("duration_ms", 0) or 0)
        if entry.get("status") != "success":
            errors += 1

    def _sorted(d):
        return dict(sorted(d.items(), key=lambda kv: -kv[1]["cost"]))

    slowest = max(logs or [], key=lambda e: e.get("duration_ms", 0), default=None)
    return {
        # 6dp, not 4: a single cheap call costs ~$0.00002 and rounding to 4
        # places reports it as exactly zero, which reads as "this was free".
        "total_cost_usd": round(total["cost"], 6),
        "total_calls": total["calls"],
        "total_tokens_in": total["in"],
        "total_tokens_out": total["out"],
        "cached_tokens": total["cached"],
        "errors": errors,
        "slowest_call_ms": (slowest or {}).get("duration_ms", 0),
        "slowest_call_purpose": (slowest or {}).get("purpose", ""),
        "by_purpose": _sorted(by_purpose),
        "by_model": _sorted(by_model),
    }


def _sanitize(text: str) -> str:
    """Remove null bytes and other chars PostgreSQL JSON can't store."""
    return text.replace("\x00", "").encode("utf-8", errors="replace").decode("utf-8")


def _log_preview(text: str, limit: int = 200) -> str:
    """
    Build a console-safe preview string.
    Uses ASCII with backslash escapes so Windows cp1252 logging never crashes.
    """
    compact = _sanitize(text[:limit]).replace("\n", " ").replace("\r", " ")
    return compact.encode("ascii", errors="backslashreplace").decode("ascii")


def _log_call(
    model: str,
    purpose: str,
    prompt: str,
    response: str,
    status: str,
    duration_ms: int,
    usage: dict | None = None,
    *,
    system: str | None = None,
    web_search: str | None = None,
):
    """Record an LLM call to the shared log (thread-safe).

    One row per call, carrying everything needed to answer "why did this run cost
    that much": which model, for what purpose, how long it took, how many tokens
    in/out, the exact USD charge, whether web search was on (the dominant cost
    driver for answer-engine calls), and the system prompt that shaped it.

    Also mirrors the call to Langfuse. That happens *before* the collection check
    below, because the run-scoped log is opt-in per task while tracing should
    cover every call the process makes, including ones outside an analysis run.
    """
    _record_scope_cost(usage)

    # Per-account usage meter (admin console). Buffered and fail-soft: it can
    # neither raise nor block this call.
    from core.llm import usage as usage_meter

    usage_meter.record(
        model=model,
        purpose=purpose,
        usage=usage,
        status=status,
        duration_ms=duration_ms,
        web_search=web_search,
    )

    from core.observability.tracing import record_generation

    # Sanitized for the same reason the stored copy below is: a null byte or a
    # lone surrogate from a model response is rejected by the Postgres JSON that
    # backs Langfuse too, and there it fails silently in a background flush.
    # Not truncated here - record_generation applies its own, larger limit, and
    # the 1000/3000 caps below exist to bound a database column.
    record_generation(
        model=model,
        purpose=purpose,
        prompt=_sanitize(prompt or ""),
        response=_sanitize(response or ""),
        status=status,
        duration_ms=duration_ms,
        usage=usage,
        system=_sanitize(system) if system else system,
        web_search=web_search,
    )

    with _log_lock:
        if _collected_logs is None:
            return  # Not collecting

        label = MODEL_LABELS.get(model, model)
        _collected_logs.append(
            {
                "model": label,
                "model_id": model,
                "purpose": purpose,
                "prompt": _sanitize(prompt[:1000]),
                "prompt_chars": len(prompt or ""),
                "system": _sanitize((system or "")[:1000]),
                "web_search": web_search or "",
                "response": _sanitize(response[:3000]),
                "status": status,
                "duration_ms": duration_ms,
                "usage": usage or {},
            }
        )


# ── Helpers ───────────────────────────────────────────────────────────────


def _get_openrouter_key() -> str | None:
    return os.environ.get("OPENROUTER_API_KEY", "").strip() or None


def _get_google_key() -> str | None:
    return os.environ.get("GOOGLE_API_KEY", "").strip() or None


def _pick_model(preferred: str | None = None, tier: str | None = None) -> str:
    """Pick a model. Precedence: explicit ``preferred`` nickname (back-compat) ->
    ``tier`` (cheap/medium/strong) -> round-robin rotation."""
    if preferred and preferred in MODELS:
        return MODELS[preferred]

    if tier and tier in TIERS:
        nickname = TIERS[tier]
        if nickname in MODELS:
            return MODELS[nickname]

    global _call_counter
    _call_counter += 1
    provider = MODEL_ORDER[_call_counter % len(MODEL_ORDER)]
    return MODELS[provider]


def _supports_json_object(model: str) -> bool:
    """Whether a model id accepts OpenRouter ``response_format={"type":"json_object"}``.
    Anthropic models commonly reject/ignore it, so we only send it to OpenAI/Gemini
    and keep prompt + Pydantic validation as the real correctness gate."""
    return model.startswith(("openai/", "google/"))


def is_available() -> bool:
    """Check if any LLM is available."""
    global _availability_cache
    if _availability_cache:
        return True

    if _get_openrouter_key():
        _availability_cache = True
        return True

    if _get_google_key():
        _availability_cache = True
        return True

    logger.warning("No LLM API key found. Set OPENROUTER_API_KEY or GOOGLE_API_KEY in .env")
    return False


# ── Main API ──────────────────────────────────────────────────────────────


def _cache_model_key(preferred_provider, tier, temperature, max_tokens) -> str:
    """Scope key for the response cache: different routing/params never share an entry."""
    return f"{tier or preferred_provider or 'default'}:t{temperature}:m{max_tokens}"


def _usable(text: str, accept: Callable[[str], bool] | None) -> bool:
    """Whether ``text`` may be served from, or written to, the response cache."""
    return accept is None or accept(text)


def _cache_prompt_key(prompt: str, system: str | None) -> str:
    """The cached prompt includes the system prompt, so a different brand card (or any
    other system instruction) is a different cache entry."""
    return f"{system or ''}\n\n{prompt}"


def ask_llm(
    prompt: str,
    preferred_provider: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.0,
    purpose: str = "",
    *,
    system: str | None = None,
    tier: str | None = None,
    response_format: dict | None = None,
    cache: bool = False,
    cache_org=None,
    cache_scope: str = "",
    cache_accept: Callable[[str], bool] | None = None,
) -> str:
    """
    Send a prompt to an LLM via OpenRouter, or direct Gemini as fallback.
    Returns response text string. Empty string on failure.

    Optional keyword-only extras (omitting them reproduces the previous payload):
      system:          system-role instruction sent ahead of the user prompt.
      tier:            "cheap" | "medium" | "strong" model routing (see TIERS).
      response_format: OpenAI-style dict, e.g. {"type": "json_object"} (best-effort;
                       only forwarded to models that support it).
      cache:           opt in to the semantic response cache (Epic 7). Off by default so
                       no hot path silently replays a cached answer.
      cache_org:       Organization the prompt belongs to -- scopes the cache so two
                       brands can never share an entry. Pass it whenever it is known.
      cache_scope:     extra cache partition (e.g. the brand's domain) for callers with
                       no Organization. Without it, org-less entries share one global
                       bucket, and the semantic match can cross brands: a benchmark's
                       prompt-generation request is mostly fixed template, so two
                       different domains' requests sit above the similarity floor —
                       which is how one company's report got another's buyer prompts.
                       Purely a cache partition: routing, logging and spend see the
                       unmodified ``purpose``.
      cache_accept:    optional check that an answer is usable. A cached answer that
                       fails it is ignored (a fresh call replaces it), and a fresh
                       answer that fails it is never stored. Without it an unusable
                       reply, such as an empty list, was replayed for the whole TTL.
    """
    cache_prompt = _cache_prompt_key(prompt, system)
    model_key = _cache_model_key(preferred_provider, tier, temperature, max_tokens)
    cache_purpose = f"{purpose}#{cache_scope}" if cache_scope else purpose

    if cache:
        from core.llm import cache_port

        hit = cache_port.lookup(cache_prompt, purpose=cache_purpose, model_key=model_key, org=cache_org)
        if hit is not None and _usable(hit, cache_accept):
            return hit

    text, _ = ask_llm_with_citations(
        prompt,
        preferred_provider=preferred_provider,
        max_tokens=max_tokens,
        temperature=temperature,
        purpose=purpose,
        system=system,
        tier=tier,
        response_format=response_format,
    )

    if cache and text and _usable(text, cache_accept):
        from core.llm import cache_port

        cache_port.store(cache_prompt, text, purpose=cache_purpose, model_key=model_key, org=cache_org)
    return text


def ask_llm_with_citations(
    prompt: str,
    preferred_provider: str | None = None,
    max_tokens: int = 1024,
    temperature: float = 0.0,
    purpose: str = "",
    *,
    system: str | None = None,
    tier: str | None = None,
    response_format: dict | None = None,
    model_override: str | None = None,
    web_search: str | None = None,
    allow_fallback: bool = True,
    timeout: int | None = None,
) -> tuple[str, list[dict]]:
    """
    Send a prompt to an LLM and return (text, citations[]).

    Citations come from provider-specific fields OpenRouter passes through
    (Perplexity `citations`, annotations with `url_citation`, Gemini grounding).
    Empty list when the provider does not attach source metadata.

    See ``ask_llm`` for the keyword-only ``system`` / ``tier`` / ``response_format`` extras.

    ``model_override`` sends an explicit model id (used by answer-engine
    simulation, whose model set is separate from ``MODELS``). ``web_search``
    enables the OpenRouter web plugin ("native" or "exa"). ``allow_fallback=False``
    stops a failed call from being retried on a *different vendor's* model, which
    matters whenever the caller attributes the answer to a named engine.
    """
    if not is_available():
        return ("", [])

    openrouter_key = _get_openrouter_key()

    if openrouter_key:
        return _call_openrouter(
            prompt,
            preferred_provider,
            max_tokens,
            temperature,
            openrouter_key,
            purpose,
            system=system,
            tier=tier,
            response_format=response_format,
            model_override=model_override,
            web_search=web_search,
            allow_fallback=allow_fallback,
            timeout=timeout,
        )
    else:
        return (
            _call_gemini_direct(
                prompt, purpose, system=system, temperature=temperature, response_format=response_format
            ),
            [],
        )


def _cache_last_block(msg: dict) -> dict:
    """Return a copy of an OpenAI-style message with an ephemeral cache_control
    breakpoint on its final content block (Anthropic caches the prefix up to and
    including it). Handles both string and structured-list content."""
    m = dict(msg)
    content = m.get("content")
    mark = {"type": "ephemeral"}
    if isinstance(content, str):
        if not content:
            return m  # nothing to cache (e.g. assistant tool_calls stub)
        m["content"] = [{"type": "text", "text": content, "cache_control": mark}]
    elif isinstance(content, list) and content:
        last = content[-1]
        last = dict(last) if isinstance(last, dict) else {"type": "text", "text": str(last)}
        last["cache_control"] = mark
        m["content"] = list(content[:-1]) + [last]
    return m


# A caller may put this once in its system message, between text that is the same on every
# call and text that changes. The fixed part then gets its own cache breakpoint. The marker
# itself is never sent to a model.
CACHE_BREAK = "\n\n<<<cache-break>>>\n\n"


def _split_system(messages: list[dict]) -> list[dict]:
    """``messages`` with a system prompt holding ``CACHE_BREAK`` cut there into two text blocks."""
    content = messages[0].get("content") if messages and messages[0].get("role") == "system" else None
    if not isinstance(content, str) or CACHE_BREAK not in content:
        return messages
    fixed, _, live = content.partition(CACHE_BREAK)
    blocks = [{"type": "text", "text": f"{fixed}\n\n"}, {"type": "text", "text": live}]
    return [{**messages[0], "content": [b for b in blocks if b["text"].strip()]}, *messages[1:]]


def _cache_system(msg: dict) -> dict:
    """The system message with a breakpoint on its last block and, when split, on its first."""
    marked = _cache_last_block(msg)
    content = marked.get("content")
    if isinstance(content, list) and len(content) > 1:
        marked["content"] = [{**content[0], "cache_control": {"type": "ephemeral"}}, *content[1:]]
    return marked


def _with_anthropic_cache(messages: list[dict], tools: list[dict]) -> tuple[list[dict], list[dict]]:
    """Add ephemeral cache breakpoints so a multi-round Anthropic tool loop
    re-reads its stable prefix (tools + system + prior turns) from cache.

    Up to four breakpoints, the most Anthropic allows: the tools, the fixed part of
    a system message split by ``CACHE_BREAK``, the whole system message, and the last
    message with content (caches the running conversation, which is where the big
    re-sent file reads accumulate).
    """
    msgs = list(messages)
    # system prefix
    if msgs and msgs[0].get("role") == "system":
        msgs[0] = _cache_system(msgs[0])
    # running conversation tail (skip content-less assistant tool_calls stubs)
    if len(msgs) > 1 and msgs[-1].get("content"):
        msgs[-1] = _cache_last_block(msgs[-1])
    # cache the (stable, sizeable) tool definitions too — mark the last one
    send_tools = tools
    if tools:
        send_tools = list(tools[:-1]) + [{**tools[-1], "cache_control": {"type": "ephemeral"}}]
    return msgs, send_tools


def ask_llm_with_tools(
    messages: list[dict],
    tools: list[dict],
    *,
    preferred_provider: str = "sonnet",
    max_tokens: int = 4096,
    temperature: float = 0.0,
    purpose: str = "",
) -> dict:
    """One tool-calling round-trip via OpenRouter (OpenAI-compatible function calling).

    The caller owns the ``messages`` list and the agent loop; this just sends one
    request and returns what the model said. Returns::

        {
          "message": <raw assistant message dict>,   # append verbatim to messages
          "text": str,                                # assistant content (may be "")
          "tool_calls": [{"id", "name", "arguments": <parsed dict>}],
          "finish_reason": str,
        }

    A successful call also returns ``"usage"`` (tokens and the call's USD
    ``cost``, see ``_extract_usage``); failed calls return no usage.

    Requires ``OPENROUTER_API_KEY`` — tool calling isn't available on the direct
    Gemini fallback, so a missing key yields ``finish_reason="no_key"``.
    """
    import json as _json

    api_key = _get_openrouter_key()
    if not api_key:
        return {"message": {}, "text": "", "tool_calls": [], "finish_reason": "no_key"}

    model = MODELS.get(preferred_provider) or MODELS["sonnet"]
    # Anthropic prompt caching: a tool-loop re-sends the same tools + system
    # prompt + already-read files as fresh input on every round. Marking the
    # stable prefix with ephemeral cache_control lets Anthropic bill those
    # repeated tokens at ~10%. Pure cost win, no behaviour change; only applied
    # to Anthropic models (OpenRouter ignores the field for other providers, but
    # we gate anyway to be safe).
    messages = _split_system(messages)
    send_messages, send_tools = messages, tools
    if model.startswith("anthropic/"):
        send_messages, send_tools = _with_anthropic_cache(messages, tools)

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://optiminastic.com",
        "X-Title": "GEO Fix Agent",
    }
    payload = {
        "model": model,
        "messages": send_messages,
        "tools": send_tools,
        "tool_choice": "auto",
        "max_tokens": max_tokens,
        "temperature": temperature,
    }

    t0 = time.time()
    try:
        try:
            resp = requests.post(OPENROUTER_API_URL, headers=headers, json=payload, timeout=120)
        except requests.ConnectionError:
            # A dropped connection, not a slow answer: asking again is safe, nothing was changed.
            resp = requests.post(OPENROUTER_API_URL, headers=headers, json=payload, timeout=120)
        duration_ms = int((time.time() - t0) * 1000)
    except Exception as exc:
        logger.warning("[LLM TOOLS ERROR] %s: %s", model, exc)
        return {"message": {}, "text": "", "tool_calls": [], "finish_reason": "error"}

    if resp.status_code != 200:
        logger.warning("[LLM TOOLS FAILED] %s HTTP %d: %s", model, resp.status_code, resp.text[:200])
        _log_call(
            model, purpose, _log_preview(str(messages), 500), f"HTTP {resp.status_code}", "error", duration_ms
        )
        return {"message": {}, "text": "", "tool_calls": [], "finish_reason": "error"}

    data = resp.json()
    choice = (data.get("choices") or [{}])[0]
    msg = choice.get("message", {}) or {}
    parsed: list[dict] = []
    for tc in msg.get("tool_calls") or []:
        fn = tc.get("function", {}) or {}
        try:
            args = _json.loads(fn.get("arguments") or "{}")
        except (ValueError, TypeError):
            args = {}
        parsed.append({"id": tc.get("id", ""), "name": fn.get("name", ""), "arguments": args})

    text = (msg.get("content") or "").strip()
    usage = _extract_usage(data)
    _log_call(
        model,
        purpose,
        _log_preview(str(messages), 500),
        text or f"[{len(parsed)} tool_calls]",
        "success",
        duration_ms,
        usage,
    )
    return {
        "message": msg,
        "text": text,
        "tool_calls": parsed,
        "finish_reason": choice.get("finish_reason", ""),
        "usage": usage,
    }


def _content_of(data: dict) -> str:
    """Assistant text from an OpenRouter response, always a string.

    ``message.content`` is genuinely ``null`` in two real cases: a reasoning
    model that burned its whole token budget before emitting an answer
    (``finish_reason: "length"``), and a refusal. The key is present, so a
    ``.get("content", "")`` default does not save you - it returns None, and the
    next thing that touches it (a log preview slice) raises
    "'NoneType' object is not subscriptable" and takes out the whole call.
    """
    try:
        choices = data.get("choices") or [{}]
        message = (choices[0] or {}).get("message") or {}
        return message.get("content") or ""
    except (AttributeError, IndexError, TypeError):
        return ""


def _extract_usage(data: dict) -> dict:
    """Pull token usage **and cost** from an OpenRouter response.

    OpenRouter returns the exact charge for the call in ``usage.cost`` (plus
    cache and reasoning token counts) on every response, with no extra request
    and no flag to set. This used to keep only the three token counts and drop
    the rest, which meant nothing in the system knew what a run cost - the only
    way to find out was to read the OpenRouter dashboard afterwards.

    ``cost`` is USD for this single call. ``cached_tokens`` matters because
    cached input is billed at a fraction of the normal rate, so a high ratio is
    the signal that prompt caching is actually working.
    """
    usage = data.get("usage") or {}
    prompt_details = usage.get("prompt_tokens_details") or {}
    completion_details = usage.get("completion_tokens_details") or {}
    return {
        "prompt_tokens": int(usage.get("prompt_tokens", 0) or 0),
        "completion_tokens": int(usage.get("completion_tokens", 0) or 0),
        "total_tokens": int(usage.get("total_tokens", 0) or 0),
        "cost": float(usage.get("cost", 0.0) or 0.0),
        "cached_tokens": int(prompt_details.get("cached_tokens", 0) or 0),
        "reasoning_tokens": int(completion_details.get("reasoning_tokens", 0) or 0),
    }


def _extract_citations_from_openrouter(data: dict) -> list[dict]:
    """
    Pull structured citations from an OpenRouter JSON response.

    Handles three provider shapes OpenRouter passes through:
      1. Perplexity: top-level `citations: [url, url, ...]` (list of strings).
      2. `:online` / web-search models: `choices[0].message.annotations[]`
         with entries like {type: "url_citation", url_citation: {url, title, content}}.
      3. Gemini grounding: sometimes surfaces in `choices[0].message.grounding_metadata`
         (`grounding_chunks[].web.uri`).

    Deduplicated by URL in first-seen order. Returns [{url, title, snippet, position}].
    """
    from urllib.parse import urlparse

    out: list[dict] = []
    seen: set[str] = set()

    def _add(url: str, title: str = "", snippet: str = "") -> None:
        if not isinstance(url, str):
            return
        u = url.strip()
        if not u or not u.startswith(("http://", "https://")):
            return
        if u in seen:
            return
        try:
            if not urlparse(u).netloc:
                return
        except Exception:
            return
        seen.add(u)
        out.append(
            {
                "url": u[:2048],
                "title": (title or "")[:512],
                "snippet": (snippet or "")[:2000],
                "position": len(out) + 1,
            }
        )

    try:
        # 1. Perplexity — top-level citations array (list of URL strings)
        top_cites = data.get("citations")
        if isinstance(top_cites, list):
            for c in top_cites:
                if isinstance(c, str):
                    _add(c)
                elif isinstance(c, dict):
                    _add(c.get("url", ""), c.get("title", ""), c.get("snippet") or c.get("content", ""))

        # 2. Annotations on the assistant message (OpenAI :online, web-search models)
        message = (data.get("choices") or [{}])[0].get("message", {}) or {}
        annotations = message.get("annotations") or []
        if isinstance(annotations, list):
            for ann in annotations:
                if not isinstance(ann, dict):
                    continue
                if ann.get("type") == "url_citation" and isinstance(ann.get("url_citation"), dict):
                    uc = ann["url_citation"]
                    _add(uc.get("url", ""), uc.get("title", ""), uc.get("content", ""))
                elif ann.get("type") == "url" and ann.get("url"):
                    _add(ann.get("url", ""), ann.get("title", ""), ann.get("snippet", ""))

        # 3. Gemini-style grounding metadata (occasionally passed through)
        grounding = message.get("grounding_metadata") or message.get("groundingMetadata")
        if isinstance(grounding, dict):
            chunks = grounding.get("grounding_chunks") or grounding.get("groundingChunks") or []
            for ch in chunks:
                web = (ch or {}).get("web") or {}
                _add(web.get("uri", ""), web.get("title", ""))
    except Exception as exc:
        logger.debug("citation extraction failed: %s", exc)

    return out


def _build_messages(prompt: str, system: str | None) -> list[dict]:
    """OpenAI-style message list, with an optional leading system message."""
    messages: list[dict] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})
    return messages


# A connection that fails before any response (SSL EOF, connection aborted) means the
# request never reached the provider: safe to retry, nothing was charged or run.
CONNECTION_RETRIES = 2
CONNECTION_RETRY_BACKOFF_SEC = (0.5, 1.5)


def _post_with_connection_retry(url: str, headers: dict, payload: dict, timeout):
    for attempt in range(CONNECTION_RETRIES + 1):
        try:
            return requests.post(url, headers=headers, json=payload, timeout=timeout)
        except requests.Timeout:
            raise  # the provider may have the request: never retried here
        except requests.ConnectionError as exc:
            if attempt == CONNECTION_RETRIES:
                raise
            delay = CONNECTION_RETRY_BACKOFF_SEC[attempt] + random.uniform(0, 0.5)
            logger.warning("OpenRouter connection failed (%s); retrying in %.1fs", type(exc).__name__, delay)
            time.sleep(delay)
    raise RuntimeError("unreachable")


def _call_openrouter(
    prompt: str,
    preferred_provider: str | None,
    max_tokens: int,
    temperature: float,
    api_key: str,
    purpose: str = "",
    *,
    system: str | None = None,
    tier: str | None = None,
    response_format: dict | None = None,
    model_override: str | None = None,
    web_search: str | None = None,
    allow_fallback: bool = True,
    timeout: int | None = None,
    _rate_limit_retried: bool = False,
) -> tuple[str, list[dict]]:
    """Call OpenRouter API. Returns (text, citations[]).

    A rate-limited call (429) waits as asked (at most 5 s) and retries the same model
    once; an account error (401/402/403) gives up at once; any other failure falls
    back to at most ``MAX_FALLBACKS`` cheap models.
    """
    model = model_override or _pick_model(preferred_provider, tier)

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": "https://optiminastic.com",
        "X-Title": "GEO Analyzer",
    }

    payload = {
        "model": model,
        "messages": _build_messages(prompt, system),
        "max_tokens": max_tokens,
        "temperature": temperature,
    }
    # Best-effort JSON mode: only send to models that accept it so Anthropic
    # never 400s. Correctness is enforced downstream by Pydantic validation.
    if response_format and _supports_json_object(model):
        payload["response_format"] = response_format
    if web_search:
        payload["plugins"] = [{"id": "web", "engine": web_search}]

    prompt_preview = _log_preview(prompt, 120)
    logger.info('[LLM REQUEST] >> %s | %s | prompt: "%s..."', model, purpose, prompt_preview)

    # Web search adds a retrieval round trip before generation, so the 30s budget
    # that suits a plain completion is not enough. An explicit timeout wins: a
    # caller blocking an HTTP request needs a far shorter leash than a queued run.
    if timeout is None:
        timeout = WEB_SEARCH_TIMEOUT_SEC if web_search else DEFAULT_TIMEOUT_SEC

    t0 = time.time()
    try:
        resp = _post_with_connection_retry(OPENROUTER_API_URL, headers, payload, timeout)
        duration_ms = int((time.time() - t0) * 1000)

        if resp.status_code == 200:
            data = resp.json()
            content = _content_of(data)
            citations = _extract_citations_from_openrouter(data)
            usage = _extract_usage(data)
            response_preview = _log_preview(content, 200)
            logger.info(
                '[LLM RESPONSE] << %s | %dms | %d chars | %d citations | "%s..."',
                model,
                duration_ms,
                len(content),
                len(citations),
                response_preview,
            )
            _log_call(
                model,
                purpose,
                prompt,
                content.strip(),
                "success",
                duration_ms,
                usage=usage,
                system=system,
                web_search=web_search,
            )
            return (content.strip(), citations)

        logger.warning("[LLM FAILED] << %s | HTTP %d: %s", model, resp.status_code, resp.text[:200])
        _log_call(model, purpose, prompt, f"HTTP {resp.status_code}", "error", duration_ms)
        if resp.status_code in ACCOUNT_ERRORS:
            logger.error(
                "[LLM] OpenRouter account problem (HTTP %d); not trying other models", resp.status_code
            )
            _flag_account_problem(resp.status_code)
            return ("", [])
        if resp.status_code == RATE_LIMITED and not _rate_limit_retried:
            time.sleep(_retry_after_seconds(resp))
            return _call_openrouter(
                prompt,
                preferred_provider,
                max_tokens,
                temperature,
                api_key,
                purpose,
                system=system,
                tier=tier,
                response_format=response_format,
                model_override=model,
                web_search=web_search,
                allow_fallback=allow_fallback,
                timeout=timeout,
                _rate_limit_retried=True,
            )
        if not allow_fallback:
            return ("", [])
        return _retry_with_next(
            prompt,
            model,
            max_tokens,
            temperature,
            api_key,
            headers,
            purpose,
            system=system,
            response_format=response_format,
        )

    except requests.Timeout:
        duration_ms = int((time.time() - t0) * 1000)
        logger.warning("OpenRouter timeout for %s", model)
        _log_call(model, purpose, prompt, "Timeout", "error", duration_ms)
        if not allow_fallback:
            return ("", [])
        return _retry_with_next(
            prompt,
            model,
            max_tokens,
            temperature,
            api_key,
            headers,
            purpose,
            system=system,
            response_format=response_format,
        )
    except Exception as exc:
        duration_ms = int((time.time() - t0) * 1000)
        logger.warning("OpenRouter error for %s: %s", model, exc)
        _log_call(model, purpose, prompt, str(exc), "error", duration_ms)
        return ("", [])


def _retry_with_next(
    prompt: str,
    failed_model: str,
    max_tokens: int,
    temperature: float,
    api_key: str,
    headers: dict,
    purpose: str = "",
    *,
    system: str | None = None,
    response_format: dict | None = None,
) -> tuple[str, list[dict]]:
    """Try up to ``MAX_FALLBACKS`` cheap models after a failure. Returns (text, citations[])."""
    candidates = [m for m in dict.fromkeys(FALLBACK_MODELS) if m != failed_model][:MAX_FALLBACKS]
    for model in candidates:
        t0 = time.time()
        try:
            payload = {
                "model": model,
                "messages": _build_messages(prompt, system),
                "max_tokens": max_tokens,
                "temperature": temperature,
            }
            if response_format and _supports_json_object(model):
                payload["response_format"] = response_format
            resp = requests.post(
                OPENROUTER_API_URL,
                headers=headers,
                json=payload,
                timeout=30,
            )
            duration_ms = int((time.time() - t0) * 1000)
            if resp.status_code in ACCOUNT_ERRORS:
                logger.error(
                    "[LLM] OpenRouter account problem (HTTP %d); stopping fallbacks", resp.status_code
                )
                _flag_account_problem(resp.status_code)
                return ("", [])
            if resp.status_code == 200:
                data = resp.json()
                content = _content_of(data)
                citations = _extract_citations_from_openrouter(data)
                logger.info("Fallback to %s succeeded (%dms)", model, duration_ms)
                _log_call(model, purpose + " (retry)", prompt, content.strip(), "success", duration_ms)
                return (content.strip(), citations)
        except Exception:
            continue

    return ("", [])


def _call_gemini_direct(
    prompt: str,
    purpose: str = "",
    *,
    system: str | None = None,
    temperature: float = 0.0,
    response_format: dict | None = None,
) -> str:
    """Direct Gemini API call -- used when no OpenRouter key is set."""
    google_key = _get_google_key()
    if not google_key:
        return ""

    prompt_preview = _log_preview(prompt, 120)
    logger.info('[LLM REQUEST] >> gemini-direct | %s | prompt: "%s..."', purpose, prompt_preview)

    t0 = time.time()
    try:
        import google.generativeai as genai

        genai.configure(api_key=google_key)
        # system_instruction / response_mime_type are guarded: some installed SDK
        # versions reject them. On TypeError we fall back to prompt-only (with the
        # system text prepended so the instruction is not silently lost).
        gen_config: dict = {"temperature": temperature}
        if response_format:
            gen_config["response_mime_type"] = "application/json"
        try:
            model = genai.GenerativeModel("gemini-2.5-flash", system_instruction=system or None)
            response = model.generate_content(prompt, generation_config=gen_config)
        except TypeError:
            effective_prompt = f"{system}\n\n{prompt}" if system else prompt
            model = genai.GenerativeModel("gemini-2.5-flash")
            response = model.generate_content(
                effective_prompt, generation_config={"temperature": temperature}
            )
        text = response.text.strip()
        duration_ms = int((time.time() - t0) * 1000)
        response_preview = _log_preview(text, 200)
        logger.info(
            '[LLM RESPONSE] << gemini-direct | %dms | %d chars | "%s..."',
            duration_ms,
            len(text),
            response_preview,
        )
        _log_call("gemini-direct", purpose, prompt, text, "success", duration_ms)
        return text
    except Exception as exc:
        duration_ms = int((time.time() - t0) * 1000)
        logger.warning("[LLM FAILED] << gemini-direct | %s", exc)
        _log_call("gemini-direct", purpose, prompt, str(exc), "error", duration_ms)
        return ""


def ask_answer_engines(
    prompt: str,
    engines: list[str] | None = None,
    purpose: str = "",
    max_tokens: int = 1024,
    *,
    timeout: int | None = None,
) -> dict[str, dict]:
    """Ask each consumer answer engine the prompt **with web search enabled**.

    This is what prompt tracking and visibility probes must use. Unlike
    ``ask_multiple_llms_with_citations`` it resolves models from
    ``ANSWER_ENGINES`` rather than ``MODELS``, turns on the web plugin, and
    disables cross-vendor fallback so an engine's answer is always genuinely
    that engine's answer. An engine that fails yields an empty string, which
    the caller records as "no answer" rather than silently substituting another
    model's response under the wrong label.

    Note for callers weighing cost: the engine is asked the buyer question ALONE.
    The brand is never part of the query — it is matched against the reply
    afterwards — so the answer to "best tools for X" is the same text whoever
    asked. That is what makes the reply cacheable across brands; see
    ``prompt_tracker.fire_prompt_across_engines(cache_ttl=...)``, which owns that
    cache because it lives in the Django app and this module stays framework-free.

    Returns: {"gpt": {"text": ..., "citations": [...]}, ...}
    """
    if not is_available() or not _get_openrouter_key():
        # Web search requires OpenRouter; the direct-Gemini fallback cannot
        # provide it, and an ungrounded answer here is worse than no answer.
        logger.warning("Answer-engine probe skipped: OpenRouter key required for web search")
        return {}

    selected = [e for e in (engines or TRACKED_ENGINES) if e in ANSWER_ENGINES]
    if not selected:
        return {}

    def _call_engine(nickname: str):
        spec = ANSWER_ENGINES[nickname]
        text, citations = ask_llm_with_citations(
            prompt,
            purpose=f"{purpose} [{nickname}]".strip(),
            max_tokens=max_tokens,
            model_override=spec["model"],
            web_search=spec["search"],
            allow_fallback=False,
            timeout=timeout,
        )
        return nickname, {"text": text, "citations": citations, "model": spec["model"]}

    def _no_answer(nickname: str) -> dict:
        return {"text": "", "citations": [], "model": ANSWER_ENGINES[nickname]["model"]}

    results: dict[str, dict] = {}
    # Not a `with` block: leaving it would wait for every thread, including an engine
    # still running past the deadline. ``timeout`` is a real wall-clock deadline here:
    # the HTTP read timeout alone never fires, because OpenRouter keeps a slow request
    # alive with keep-alive bytes (one engine took 124s against a 30s read timeout).
    executor = ThreadPoolExecutor(max_workers=max(1, len(selected)))
    # Pool workers do not inherit contextvars; carry the cost scope and
    # run identity across explicitly.
    futures = {executor.submit(propagate(_call_engine), e): e for e in selected}
    try:
        for future in as_completed(futures, timeout=timeout):
            nickname = futures[future]
            try:
                nickname, payload = future.result()
                results[nickname] = payload
            except Exception as exc:
                logger.warning("Answer-engine call failed for %s: %s", nickname, exc)
                results[nickname] = _no_answer(nickname)
    except FuturesTimeout:
        late = [e for e in selected if e not in results]
        logger.warning("Answer engines past the %ss deadline, recorded as no answer: %s", timeout, late)
        for nickname in late:
            results[nickname] = _no_answer(nickname)
    finally:
        executor.shutdown(wait=False, cancel_futures=True)

    return results
