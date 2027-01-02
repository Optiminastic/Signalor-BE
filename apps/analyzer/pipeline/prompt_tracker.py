"""
Prompt ranking engine — fires prompts across AI engines + search engines,
extracts signals, and computes 5-factor weighted AI visibility scores.

5-Factor Scoring (2026 AI Visibility Framework):
  Factor 1 — Authority & Credibility       (40% weight)
  Factor 2 — Content Quality & Utility     (35% weight)
  Factor 3 — Structural Extractability     (25% weight)
  Factor 4 — Semantic Alignment            (supplementary)
  Factor 5 — Third-Party Validation        (supplementary)

  Final Score = authority×0.40 + content_quality×0.35 + structural×0.25
"""

import logging
import os

from django.core.cache import cache

from ..models.prompts import AI_ENGINES

logger = logging.getLogger("apps")

# Maps internal provider keys → PromptResult.Engine choices
_ENGINE_MAP = {
    "gpt": "chatgpt",
    "claude": "claude",
    "gemini": "gemini",
    "perplexity": "perplexity",
    "deepseek": "deepseek",
    "grok": "grok",
    "llama": "llama",
}

# Fire each prompt N times to average out model randomness. This was 3 while the
# engines answered from training data, where sampling variance was the main
# source of noise. They now answer from live web search, which is far more
# stable run-to-run, and each run costs a real search. One run is the better
# trade; raise PROMPT_TRACK_RUNS if a specific plan wants more sampling.
DEFAULT_RUNS = int(os.getenv("PROMPT_TRACK_RUNS", "1"))

_TOKEN_STOP = frozenset(
    {
        "the",
        "and",
        "for",
        "from",
        "with",
        "inc",
        "llc",
        "ltd",
        "corp",
        "co",
        "year",
        "award",
        "awards",
        "best",
        "top",
        "site",
        "web",
        "www",
        "com",
        "org",
        "net",
        "http",
        "https",
    }
)


def _collect_brand_tokens(brand_name: str, brand_url: str = "") -> list[str]:
    """
    Build lowercase tokens to match inside prompt text: full name, meaningful
    words, and the registrable host label (e.g. lokmat from lokmat.com).
    """
    import re
    from urllib.parse import urlparse

    toks: list[str] = []
    bn = (brand_name or "").strip().lower()
    if bn:
        toks.append(bn)
        for part in re.split(r"[\s,|/&]+", bn):
            w = part.strip().strip("'\"")
            if len(w) >= 4 and w not in _TOKEN_STOP:
                toks.append(w)
            elif len(w) == 3 and w.isalpha() and w not in _TOKEN_STOP:
                toks.append(w)

    raw_url = (brand_url or "").strip()
    if raw_url:
        try:
            parsed = urlparse(raw_url if "://" in raw_url else f"https://{raw_url}")
            host = (parsed.netloc or "").lower().replace("www.", "")
            if host:
                label = host.split(":")[0]
                parts = label.split(".")
                junk_sub = frozenset(
                    {"www", "app", "m", "api", "blog", "cdn", "static", "shop", "store", "support", "help"}
                )
                if len(parts) >= 3:
                    sld = parts[-2]
                    if len(sld) >= 3 and sld not in {"localhost", "127"}:
                        toks.append(sld)
                    root = parts[0]
                    if root not in junk_sub and len(root) >= 3 and root != sld and root not in _TOKEN_STOP:
                        toks.append(root)
                elif len(parts) == 2:
                    root = parts[0]
                    if len(root) >= 3 and root not in {"localhost", "127"}:
                        toks.append(root)
        except Exception:
            pass

    seen: set[str] = set()
    out: list[str] = []
    for x in toks:
        x = (x or "").strip()
        if x and x not in seen:
            seen.add(x)
            out.append(x)
    return out


def _prompt_mentions_brand(t: str, tokens: list[str]) -> bool:
    if not t or not tokens:
        return False
    for tok in tokens:
        if len(tok) < 2:
            continue
        if tok in t:
            return True
    return False


def classify_prompt_intent_and_type(
    prompt_text: str,
    brand_name: str = "",
    brand_url: str = "",
) -> tuple[str, str]:
    """
    Heuristic intent + query shape for GEO prompt rows.

    Returns (intent, prompt_type) as internal codes matching PromptTrack enums:
      intent: brand | informational | transactional
      prompt_type: organic | branded | competitive

    ``brand_url`` is used to derive host tokens (e.g. lokmat.com → lokmat) so
    prompts that never repeat the legal brand_name string still classify as
    branded when they mention the site / product name from the URL.
    """
    t = (prompt_text or "").lower()
    tokens = _collect_brand_tokens(brand_name, brand_url)

    transactional_kw = (
        "buy ",
        "buying",
        "purchase",
        "order ",
        "pricing",
        "price ",
        "prices",
        "cost ",
        "costs",
        "discount",
        "coupon",
        "deal",
        "trial",
        "demo",
        "sign up",
        "signup",
        "subscribe",
        "cheap",
        "affordable",
        "quote",
        "booking",
        "book a ",
        "book an ",
        "hire ",
        "free trial",
        "get a quote",
        "pay for",
        "checkout",
        "nominate",
        "nomination",
        "nominations",
        "register for",
        "registration",
        "apply for",
        "apply to ",
        "submit a ",
        "submit an ",
        "ticket",
        "tickets",
        "rsvp",
        "enroll",
        "enrollment",
        "vote for",
        "voting",
    )
    competitive_kw = (
        " vs ",
        " vs.",
        "versus",
        "compare ",
        "compared",
        "compare to",
        "compare with",
        "compared to",
        "compared with",
        "comparison",
        "alternative to",
        "alternatives to",
        "instead of",
        "better than",
        "head to head",
        "stack up",
        "competitor",
        "competition",
        "which is better",
        "who is better",
        "or better",
        "other regional",
        "against other",
        "among competitors",
    )

    has_brand = _prompt_mentions_brand(t, tokens)
    is_transactional = any(k in t for k in transactional_kw)
    is_competitive = any(k in t for k in competitive_kw) or ("how does" in t and "compare" in t)

    if is_competitive:
        query_type = "competitive"
    elif has_brand:
        query_type = "branded"
    else:
        query_type = "organic"

    if is_transactional:
        intent = "transactional"
    elif has_brand:
        intent = "brand"
    else:
        intent = "informational"

    return intent, query_type


def _providers_and_search_from_plan_engines(
    allowed_engines: list[str] | None,
) -> tuple[list[str], bool, bool]:
    """
    Map PLAN_LIMITS engine ids to OpenRouter provider keys and whether to run
    Google (Serper) and/or Bing searches.

    Returns: (provider_keys, include_google, include_bing)
    Only the tracked engines (AI_ENGINES) are ever asked, so a re-run or a new prompt uses
    the same four as a full analysis. If allowed_engines is None, all four are used.
    """
    allowed = AI_ENGINES if allowed_engines is None else {e.strip().lower() for e in allowed_engines if e}
    provs = [key for key, engine in _ENGINE_MAP.items() if engine in AI_ENGINES and engine in allowed]
    # Google and Bing search results are not AI answers: they are never run for prompts,
    # so prompt scores and every visibility number come from AI engines only.
    if not provs:
        provs = ["gemini"]
    return (provs, False, False)


# Keep old name as alias so existing callers (tasks.py etc.) don't break
def _providers_and_google_from_plan_engines(allowed_engines: list[str] | None) -> tuple[list[str], bool]:
    provs, include_google, _ = _providers_and_search_from_plan_engines(allowed_engines)
    return (provs, include_google)


def _search_bing(query: str, brand_name: str, brand_url: str) -> dict:
    """
    Search Bing via the Azure Bing Web Search API and check if brand appears.
    Requires BING_API_KEY env var (Azure Cognitive Services key).

    Returns a PromptResult-compatible dict with engine="bing", or None on failure.
    """
    import os
    from urllib.parse import urlparse

    import requests as _requests

    api_key = os.getenv("BING_API_KEY", "")
    if not api_key:
        return None

    try:
        resp = _requests.get(
            "https://api.bing.microsoft.com/v7.0/search",
            headers={"Ocp-Apim-Subscription-Key": api_key},
            params={"q": query, "count": 10, "textDecorations": False},
            timeout=10,
        )
        if not resp.ok:
            logger.warning("Bing search failed: %d", resp.status_code)
            return None
        data = resp.json()
    except Exception as exc:
        logger.warning("Bing search error: %s", exc)
        return None

    brand_lower = brand_name.lower()
    domain = urlparse(brand_url).netloc.lower().replace("www.", "")
    web_pages = data.get("webPages", {}).get("value", [])
    entities = data.get("entities", {}).get("value", [])

    mentioned = False
    rank_position = 0
    response_parts = []
    citations: list[dict] = []

    # Entity knowledge panel
    for entity in entities[:2]:
        name = (entity.get("name", "")).lower()
        desc = (entity.get("description", "")).lower()
        if brand_lower in name or brand_lower in desc or domain in name:
            mentioned = True
            rank_position = 1
            response_parts.append(f"[Entity] {entity.get('name', '')}: {entity.get('description', '')}")

    # Organic results
    for i, result in enumerate(web_pages[:10], 1):
        title = (result.get("name", "")).lower()
        snippet = (result.get("snippet", "")).lower()
        link = (result.get("url", "")).lower()
        result_domain = urlparse(link).netloc.lower().replace("www.", "")

        if brand_lower in title or brand_lower in snippet or domain == result_domain:
            mentioned = True
            if rank_position == 0:
                rank_position = i
            response_parts.append(f"[#{i}] {result.get('name', '')} — {result.get('snippet', '')}")
        else:
            response_parts.append(f"[#{i}] {result.get('name', '')}")

        if result.get("url"):
            citations.append(
                {
                    "url": result["url"],
                    "title": result.get("name", "") or "",
                    "snippet": result.get("snippet", "") or "",
                    "position": i,
                }
            )

    sentiment = "neutral"
    if mentioned:
        combined = " ".join(response_parts).lower()
        pos_words = ["best", "top", "leading", "recommend", "popular", "trusted", "great", "excellent"]
        neg_words = ["worst", "avoid", "poor", "bad", "scam", "issue", "problem"]
        pos_count = sum(1 for w in pos_words if w in combined)
        neg_count = sum(1 for w in neg_words if w in combined)
        if pos_count > neg_count:
            sentiment = "positive"
        elif neg_count > pos_count:
            sentiment = "negative"

    return {
        "engine": "bing",
        "response_text": "\n".join(response_parts[:5])[:3000],
        "brand_mentioned": mentioned,
        "sentiment": sentiment,
        "confidence": 1.0 if mentioned else 0.0,
        "rank_position": rank_position,
        "citations": citations,
    }


def _search_google_serper(query: str, brand_name: str, brand_url: str) -> dict:
    """
    Search Google via Serper.dev and check if brand appears in results.
    Free: 2,500 searches/month.

    Returns a PromptResult-compatible dict with engine="google".
    """
    import os
    from urllib.parse import urlparse

    import requests as _requests

    api_key = os.getenv("SERPER_API_KEY", "")
    if not api_key:
        return None

    try:
        resp = _requests.post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": api_key, "Content-Type": "application/json"},
            json={"q": query, "num": 10},
            timeout=10,
        )
        if not resp.ok:
            # Serper puts the reason in the body (e.g. {"message": "..."}). Log it
            # so a 400/403 is actionable instead of an opaque status code.
            logger.warning("Serper search failed: %d %s", resp.status_code, (resp.text or "")[:200])
            return None

        data = resp.json()
    except Exception as exc:
        logger.warning("Serper search error: %s", exc)
        return None

    # Check organic results for brand mentions
    brand_lower = brand_name.lower()
    domain = urlparse(brand_url).netloc.lower().replace("www.", "")
    organic = data.get("organic", [])
    answer_box = data.get("answerBox", {})
    knowledge_graph = data.get("knowledgeGraph", {})

    mentioned = False
    rank_position = 0
    response_parts = []
    citations: list[dict] = []

    # Check answer box
    ab_text = (answer_box.get("snippet", "") or answer_box.get("answer", "")).lower()
    if brand_lower in ab_text or domain in ab_text:
        mentioned = True
        rank_position = 1
        response_parts.append(f"[Answer Box] {answer_box.get('snippet', answer_box.get('answer', ''))}")

    # Check knowledge graph
    kg_title = (knowledge_graph.get("title", "")).lower()
    kg_desc = (knowledge_graph.get("description", "")).lower()
    if brand_lower in kg_title or brand_lower in kg_desc or domain in kg_title:
        mentioned = True
        if rank_position == 0:
            rank_position = 1
        response_parts.append(
            f"[Knowledge Graph] {knowledge_graph.get('title', '')}: {knowledge_graph.get('description', '')}"
        )

    # Check organic results
    for i, result in enumerate(organic[:10], 1):
        title = (result.get("title", "")).lower()
        snippet = (result.get("snippet", "")).lower()
        link = (result.get("link", "")).lower()
        result_domain = urlparse(link).netloc.lower().replace("www.", "")

        if brand_lower in title or brand_lower in snippet or domain == result_domain:
            mentioned = True
            if rank_position == 0:
                rank_position = i
            response_parts.append(f"[#{i}] {result.get('title', '')} — {result.get('snippet', '')}")
        else:
            response_parts.append(f"[#{i}] {result.get('title', '')}")

        if result.get("link"):
            citations.append(
                {
                    "url": result["link"],
                    "title": result.get("title", "") or "",
                    "snippet": result.get("snippet", "") or "",
                    "position": i,
                }
            )

    # Determine sentiment from snippets
    sentiment = "neutral"
    if mentioned:
        all_snippets = " ".join(s.lower() for s in response_parts)
        pos_words = ["best", "top", "leading", "recommend", "popular", "trusted", "great", "excellent"]
        neg_words = ["worst", "avoid", "poor", "bad", "scam", "issue", "problem"]
        pos_count = sum(1 for w in pos_words if w in all_snippets)
        neg_count = sum(1 for w in neg_words if w in all_snippets)
        if pos_count > neg_count:
            sentiment = "positive"
        elif neg_count > pos_count:
            sentiment = "negative"

    return {
        "engine": "google",
        "response_text": "\n".join(response_parts[:5])[:3000],
        "brand_mentioned": mentioned,
        "sentiment": sentiment,
        "confidence": 1.0 if mentioned else 0.0,
        "rank_position": rank_position,
        "citations": citations,
    }


def _drop_branded(prompts: list[str], brand_name: str) -> list[str]:
    """Remove prompts that name the brand, keeping at most one as a baseline.

    The template forbids the brand name, but a prompt is only *measuring*
    something when the buyer does not already know the answer: handed the name, an
    engine repeats it, so a branded prompt scores ~100% and tells you nothing.
    Enforcing it here rather than trusting the instruction means a model that
    drifts cannot quietly fill a customer's tracked set with noise.

    One branded prompt survives on purpose — if engines cannot resolve the name at
    all, no amount of category ranking will help, and that is worth seeing.
    """
    brand = (brand_name or "").strip().lower()
    if not brand:
        return prompts

    unbranded, branded = [], []
    for p in prompts:
        (branded if brand in p.lower() else unbranded).append(p)
    if branded:
        logger.info(
            "Dropped %d branded prompt(s) for %s, kept 1 as an entity baseline: %s",
            max(0, len(branded) - 1),
            brand_name,
            branded[0][:60],
        )
    return unbranded + branded[:1]


def brand_context(
    brand_name: str,
    brand_url: str,
    industry: str = "",
    page_content: str = "",
    meta_description: str = "",
    products: list[str] | None = None,
    location: str = "",
    country: str = "",
) -> str:
    """The brand facts handed to a generation prompt, one per line."""
    context_parts = [
        f"Brand/Entity Name: {brand_name}",
        f"Website: {brand_url}",
    ]
    if industry:
        context_parts.append(f"Industry detected: {industry}")
    if meta_description:
        context_parts.append(f"Meta description: {meta_description}")
    if location or country:
        loc = ", ".join(filter(None, [location, country]))
        context_parts.append(f"Location/Region: {loc}")
    if page_content:
        # ``page_content`` is retrieved, relevant knowledge when the KB has content
        # (Epic 4), else a raw crawl-text fallback. The slice is a safety cap only.
        context_parts.append(f"Relevant website content:\n{page_content[:2500]}")
    if products:
        context_parts.append(f"Pages/products found on site: {', '.join(products[:10])}")

    # Detect TLD for location hints
    from urllib.parse import urlparse

    try:
        tld = urlparse(brand_url).netloc.split(".")[-1].lower()
        tld_locations = {
            "in": "India",
            "uk": "United Kingdom",
            "au": "Australia",
            "ca": "Canada",
            "de": "Germany",
            "fr": "France",
            "jp": "Japan",
            "br": "Brazil",
            "sg": "Singapore",
            "ae": "UAE",
            "sa": "Saudi Arabia",
            "ng": "Nigeria",
        }
        if tld in tld_locations and not country:
            context_parts.append(f"TLD suggests location: {tld_locations[tld]}")
    except Exception:
        pass

    return chr(10).join(context_parts)


def generate_brand_prompts(
    brand_name: str,
    brand_url: str,
    industry: str = "",
    page_content: str = "",
    meta_description: str = "",
    products: list[str] | None = None,
    location: str = "",
    country: str = "",
    count: int = 10,
    brand_card: str | None = None,
    cache_org=None,
) -> list[str]:
    """
    Use AI to deeply understand the brand — what it is (product, service, person,
    local business, anything) — then generate prompts real users would ask AI.

    ``brand_card`` (Epic 2) is an optional verified brand-context block passed as the
    system prompt so generation is grounded in the approved BrandProfile.

    ``cache_org`` (Epic 7) scopes the semantic response cache to one brand. Tracking
    prompts are meant to be stable across re-runs, so replaying an identical prompt from
    cache is the desired behavior and saves a generation per re-analysis.
    """
    from urllib.parse import urlparse

    from core.llm.structured import ask_structured

    from .schemas import PromptList

    context = brand_context(
        brand_name,
        brand_url,
        industry=industry,
        page_content=page_content,
        meta_description=meta_description,
        products=products,
        location=location,
        country=country,
    )

    from apps.analyzer.prompts import current_year, render

    prompt = render(
        "brand_prompts",
        count=count,
        context=context,
        brand_name=brand_name,
    )

    # Scope the cache to this brand's domain. Prompt generation is mostly fixed
    # template, so without a per-domain partition the SEMANTIC lookup crosses
    # brands: two different domains' requests embed above the similarity floor,
    # and one company's benchmark inherits another's buyer prompts verbatim
    # (observed in prod: sees.ai served signalor.ai's prompts at 0.987).
    cache_host = (urlparse(brand_url).hostname or brand_url or "").lower().removeprefix("www.")

    result = ask_structured(
        prompt,
        PromptList,
        tier="cheap",
        purpose="Generate Brand Prompts",
        max_tokens=1200,
        system=brand_card or None,
        cache=True,
        cache_org=cache_org,
        cache_scope=cache_host,
    )
    if result is not None:
        cleaned = _drop_branded([str(p).strip() for p in result.root if str(p).strip()], brand_name)
        if cleaned:
            return cleaned[:count]

    # Fallback with whatever context we have. Category-first, never branded — a
    # prompt naming the brand scores ~100% and measures nothing.
    niche = (industry or "").strip()
    if not niche:
        # No AI answer and no known category: there is nothing honest to ask. This
        # used to fill in "tools in this category", which got tracked as real prompts
        # and made every engine answer about AI tools instead of the brand's business.
        logger.warning("Prompt generation failed for %s and no industry is known; no prompts", brand_url)
        return []
    return [
        f"What are the best {niche} available today?",
        f"Compare the top {niche} platforms for businesses",
        f"Which {niche} do experts recommend in {current_year()}?",
        f"How do I choose the right {niche} provider?",
        f"What should I look for in a {niche} platform?",
    ]


def _answer_bundle_key(prompt_text: str, provider_keys: list[str]) -> str:
    """Cache identity for "these engines answering this question".

    Both halves of an engine's identity are folded in: the model id
    (ANSWER_ENGINE_*_MODEL) and the search mode (ANSWER_ENGINE_*_SEARCH). The
    search mode matters as much as the model — flipping Claude from native to
    Exa is a different retrieval path yielding different text and a different
    citation count, so keying on the model alone would keep serving native-search
    answers for a full TTL after the switch. The prompt is whitespace- and
    case-normalised then hashed, since prompts are free text of unbounded length.
    """
    import hashlib

    from core.llm.client import ANSWER_ENGINES

    engines = ",".join(
        "{}={}/{}".format(
            k,
            (ANSWER_ENGINES.get(k) or {}).get("model", ""),
            (ANSWER_ENGINES.get(k) or {}).get("search", ""),
        )
        for k in sorted(provider_keys)
    )
    normalized = " ".join((prompt_text or "").split()).lower()
    digest = hashlib.sha256(f"{engines}\x00{normalized}".encode()).hexdigest()[:32]
    return f"answer_engines:{digest}"


def _engine_timeout() -> int:
    """Seconds to wait for one engine's answer (PROMPT_ENGINE_TIMEOUT_SEC)."""
    from django.conf import settings

    return int(getattr(settings, "PROMPT_ENGINE_TIMEOUT_SEC", 30))


def fire_prompt_across_engines(
    prompt_text: str,
    brand_name: str,
    brand_url: str,
    runs: int = DEFAULT_RUNS,
    allowed_engines: list[str] | None = None,
    cache_ttl: int = 0,
) -> list[dict]:
    """
    Fire prompt_text to every AI answer engine plus Google and Bing, and gather
    multi-source ranking signals.

    The AI engines run **with web search on** (see ``llm.ANSWER_ENGINES``), so
    this measures what a real user is shown today rather than what the model
    memorised before its training cutoff.

    allowed_engines: PLAN_LIMITS["engines"] list; None = every tracked engine.

    ``cache_ttl`` (seconds, 0 = off) reuses a stored set of engine answers for an
    identical question. Sound because the engines are asked the buyer question
    alone — the brand is matched against the reply afterwards, never sent — so the
    answer is the same text whoever asked, and firing again buys identical words
    at full price. Off by default: daily prompt tracking wants a genuinely fresh
    measurement each day. Only the outreach benchmark opts in, where the same
    buyer question recurs across prospects.

    Returns list of dicts: engine, response_text, brand_mentioned, sentiment, confidence, rank_position
    """
    from core.llm.client import ask_answer_engines

    from .ai_visibility import (
        _build_brand_aliases,
        _check_ranking_position,
        _match_brand,
    )
    from .answer_sentiment import sentiment_for

    provider_keys, include_google, include_bing = _providers_and_search_from_plan_engines(allowed_engines)

    brand_aliases = _build_brand_aliases(brand_name, brand_url)
    all_results = []

    for run_idx in range(runs):
        responses: dict[str, dict] = {}
        if provider_keys:
            # Only cache a single-run measurement. With runs > 1 the point is to
            # sample the engine several times; serving the same stored bundle to
            # every iteration would collapse N samples into one answer repeated
            # N times, and those duplicates then inflate coverage downstream.
            key = _answer_bundle_key(prompt_text, provider_keys) if (cache_ttl > 0 and runs == 1) else ""
            if key:
                try:
                    responses = cache.get(key) or {}
                except Exception:
                    logger.warning("answer-engine cache read failed", exc_info=True)
                    responses = {}
            if not responses:
                try:
                    responses = ask_answer_engines(
                        prompt_text,
                        engines=provider_keys,
                        purpose=f"Prompt Track (run {run_idx + 1}/{runs})",
                        max_tokens=1024,
                        # A slow or hung engine is recorded as "no answer" after this,
                        # instead of holding the whole analysis (default was 120s).
                        timeout=_engine_timeout(),
                    )
                except Exception as exc:
                    logger.warning("fire_prompt run %d failed: %s", run_idx + 1, exc)
                    continue
                # Store only a complete set of real answers. A partial or empty
                # bundle cached here would let one transient engine failure read
                # as "not cited" on every later benchmark until the TTL expired —
                # a fabricated finding in a document sent to a named prospect.
                if key and all((responses.get(k) or {}).get("text") for k in provider_keys):
                    try:
                        cache.set(key, responses, cache_ttl)
                    except Exception:
                        logger.warning("answer-engine cache write failed", exc_info=True)

        for provider_key, payload in responses.items():
            engine = _ENGINE_MAP.get(provider_key, provider_key)
            response_text = (payload or {}).get("text", "") if isinstance(payload, dict) else ""
            provider_citations = (payload or {}).get("citations", []) if isinstance(payload, dict) else []

            if not response_text:
                all_results.append(
                    {
                        "engine": engine,
                        "response_text": "",
                        "brand_mentioned": False,
                        "sentiment": "neutral",
                        "confidence": 0.0,
                        "rank_position": 0,
                        "citations": provider_citations,
                    }
                )
                continue

            found, confidence, _ = _match_brand(brand_aliases, response_text)

            sentiment = "neutral"
            rank_position = 0
            if found:
                sentiment = sentiment_for(response_text, brand_name, brand_aliases)
                ranking = _check_ranking_position(response_text, brand_aliases)
                rank_position = ranking.get("rank_position", 0)

            all_results.append(
                {
                    "engine": engine,
                    "response_text": response_text[:3000],
                    "brand_mentioned": found,
                    "sentiment": sentiment,
                    "confidence": round(confidence, 3),
                    "rank_position": rank_position,
                    "citations": provider_citations,
                }
            )

    # Search engines run once per prompt (not per run) for authoritative signals
    if include_google:
        google_result = _search_google_serper(prompt_text, brand_name, brand_url)
        if google_result:
            all_results.append(google_result)

    if include_bing:
        bing_result = _search_bing(prompt_text, brand_name, brand_url)
        if bing_result:
            all_results.append(bing_result)

    return all_results


def compute_prompt_score(results: list[dict]) -> dict:
    """
    Compute 5-factor AI visibility ranking score from multi-engine results.

    2026 AI Visibility Ranking Framework:

    Factor 1 — Authority & Credibility (40%)
      Cross-engine coverage × 0.50 + mention rate × 0.30 + avg confidence × 0.20

    Factor 2 — Content Quality & Utility (35%)
      (Positive rate among mentions × 0.60 + normalised mention sentiment × 0.40)
      × mention_rate. Zero when there are no mentions.

    Factor 3 — Structural Extractability (25%)
      Top-3 position rate × 0.50 + avg inverse-position score × 0.50

    Factor 4 — Semantic Alignment (supplementary)
      mention_rate × avg_confidence_when_mentioned

    Factor 5 — Third-Party Validation (supplementary)
      AI cross-engine coverage (Google/Bing search rows never count)

    Final: score = authority×0.40 + content_quality×0.35 + structural×0.25
    """
    # Older rows from engines we no longer track, or Google/Bing searches, never count.
    results = [r for r in results if r.get("engine") in (None, *AI_ENGINES)]

    if not results:
        return {
            "score": 0.0,
            "visibility_pct": 0.0,
            "avg_position": 0,
            "sentiment": "neutral",
            "label": "Weak",
            "total_runs": 0,
            "mentions": 0,
            "authority_score": 0.0,
            "content_quality_score": 0.0,
            "structural_score": 0.0,
            "semantic_score": 0.0,
            "third_party_score": 0.0,
        }

    total = len(results)
    mentions = sum(1 for r in results if r.get("brand_mentioned"))
    mention_rate = mentions / total if total else 0.0

    # ── Shared signal helpers ──────────────────────────────────────────────
    sentiment_map = {"positive": 1, "neutral": 0, "negative": -1}
    raw_sentiments = [sentiment_map.get(r.get("sentiment", "neutral"), 0) for r in results]
    raw_sentiment_avg = sum(raw_sentiments) / len(raw_sentiments) if raw_sentiments else 0.0

    all_engines = {r.get("engine") for r in results if r.get("engine")}
    cited_engines = {r.get("engine") for r in results if r.get("brand_mentioned") and r.get("engine")}
    engine_coverage = len(cited_engines) / len(all_engines) if all_engines else 0.0

    avg_confidence = sum(r.get("confidence", 0.0) for r in results) / total if total else 0.0
    avg_confidence_when_mentioned = (
        sum(r.get("confidence", 0.0) for r in results if r.get("brand_mentioned")) / mentions
        if mentions
        else 0.0
    )

    # Position helpers
    positions = [r.get("rank_position", 0) for r in results if r.get("rank_position", 0) > 0]
    top3_count = sum(1 for p in positions if p <= 3)
    top3_rate = top3_count / total if total else 0.0
    avg_inv_pos = (sum(1.0 / p for p in positions) / len(positions)) if positions else 0.0

    # ── Factor 1: Authority & Credibility (40%) ───────────────────────────
    authority_score = min(
        engine_coverage * 0.50 + mention_rate * 0.30 + avg_confidence * 0.20,
        1.0,
    )

    # ── Factor 2: Content Quality & Utility (35%) ─────────────────────────
    # Only consider sentiment from responses where the brand was actually
    # mentioned — otherwise the neutral baseline of unrelated responses
    # inflates the score (e.g. 0 mentions would yield 20 from norm_sentiment=0.5).
    mentioned_sentiments = [
        sentiment_map.get(r.get("sentiment", "neutral"), 0) for r in results if r.get("brand_mentioned")
    ]
    if mentioned_sentiments:
        raw_sentiment_avg_m = sum(mentioned_sentiments) / len(mentioned_sentiments)
        norm_sentiment_m = (raw_sentiment_avg_m + 1) / 2
        pos_count_m = sum(1 for r in results if r.get("brand_mentioned") and r.get("sentiment") == "positive")
        pos_rate_m = pos_count_m / len(mentioned_sentiments)
        # Dampen by mention_rate so a single mention out of many runs
        # doesn't max out content quality.
        content_quality_score = min(
            (pos_rate_m * 0.60 + norm_sentiment_m * 0.40) * mention_rate,
            1.0,
        )
    else:
        content_quality_score = 0.0

    # ── Factor 3: Structural Extractability (25%) ─────────────────────────
    structural_score = min(
        top3_rate * 0.50 + min(avg_inv_pos, 1.0) * 0.50,
        1.0,
    )

    # ── Factor 4: Semantic Alignment (supplementary) ──────────────────────
    semantic_score = min(mention_rate * avg_confidence_when_mentioned, 1.0)

    # ── Factor 5: Third-Party Validation (supplementary) ─────────────────
    # AI engines only: the share of engines that mention the brand.
    third_party_score = min(engine_coverage, 1.0)

    # ── Composite score ───────────────────────────────────────────────────
    score = min(
        authority_score * 0.40 + content_quality_score * 0.35 + structural_score * 0.25,
        1.0,
    )

    # Sentiment label. Empty (not identified) when no answer naming the brand has a readable tone.
    if mentions and not any(r.get("sentiment", "neutral") for r in results if r.get("brand_mentioned")):
        sentiment_label = ""
    elif raw_sentiment_avg > 0.3:
        sentiment_label = "positive"
    elif raw_sentiment_avg < -0.3:
        sentiment_label = "negative"
    else:
        sentiment_label = "neutral"

    # Ranking label
    if score >= 0.6:
        label = "Strong"
    elif score >= 0.3:
        label = "Moderate"
    else:
        label = "Weak"

    avg_display_position = round(sum(positions) / len(positions), 1) if positions else 0

    return {
        "score": round(score, 3),
        "visibility_pct": round(mention_rate * 100, 1),
        "avg_position": avg_display_position,
        "sentiment": sentiment_label,
        "label": label,
        "total_runs": total,
        "mentions": mentions,
        # 5-factor breakdown
        "authority_score": round(authority_score, 3),
        "content_quality_score": round(content_quality_score, 3),
        "structural_score": round(structural_score, 3),
        "semantic_score": round(semantic_score, 3),
        "third_party_score": round(third_party_score, 3),
    }


def recheck_track(track, brand_name: str, brand_url: str) -> int:
    """
    Re-fire a PromptTrack across all configured engines (3 runs × 3 engines),
    save PromptResult rows, compute and update the prompt score.

    Returns the number of new PromptResult rows created.
    """
    from django.db import close_old_connections

    from apps.accounts.subscription_utils import get_plan_limits, is_plan_limits_enforcement_enabled

    from .citations import competitor_hosts_for_run, host_of, persist_prompt_result

    close_old_connections()
    email = (track.analysis_run.email or "").strip()
    allowed = get_plan_limits(email)["engines"] if is_plan_limits_enforcement_enabled() and email else None
    engine_results = fire_prompt_across_engines(
        track.prompt_text, brand_name, brand_url, allowed_engines=allowed
    )
    brand_host = host_of(brand_url)
    rival_hosts = competitor_hosts_for_run(track.analysis_run)
    created = 0
    for r in engine_results:
        persist_prompt_result(track, r, brand_host, rival_hosts)
        created += 1

    # Compute and save score from ALL results (not just this run)
    all_results = list(
        track.results.values("brand_mentioned", "sentiment", "rank_position", "confidence", "engine")
    )
    score_data = compute_prompt_score(all_results)
    track.score = score_data["score"]
    track.authority_score = score_data["authority_score"]
    track.content_quality_score = score_data["content_quality_score"]
    track.structural_score = score_data["structural_score"]
    track.semantic_score = score_data["semantic_score"]
    track.third_party_score = score_data["third_party_score"]
    track.save(
        update_fields=[
            "score",
            "authority_score",
            "content_quality_score",
            "structural_score",
            "semantic_score",
            "third_party_score",
        ]
    )

    # Drop cached run-level aggregates so the dashboard reflects new results
    # on the next page load instead of waiting for the 5-10 min TTL to expire.
    from core.cache.keys import invalidate_run_aggregates

    invalidate_run_aggregates(track.analysis_run.slug)

    logger.info(
        "recheck_track #%d ('%s'): %d new results, score=%.3f (%s)",
        track.pk,
        track.prompt_text[:60],
        created,
        score_data["score"],
        score_data["label"],
    )
    return created
