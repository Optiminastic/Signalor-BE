"""DataForSEO LLM Mentions request bodies. Pure: shapes confirmed against the sandbox
(2026-11-30): multi_target_metrics takes targets=[{key, target: [...]}], 2 to 10."""

from __future__ import annotations

from dataclasses import dataclass

from .market import CHATGPT_MARKET, Market

MULTI_TARGET_PATH = "/ai_optimization/llm_mentions/multi_target_metrics/live"
TARGET_PATH = "/ai_optimization/llm_mentions/target_metrics/live"
SEARCH_PATH = "/ai_optimization/llm_mentions/search_mentions/live"

MAX_COMPETITORS = 4
QUESTION_LIMIT = 100


@dataclass(frozen=True)
class Call:
    """One paid call: where it goes, its body, and what it's for."""

    path: str
    body: dict
    purpose: str  # "totals" | "brand" | "gap"
    platform: str  # "chat_gpt" | "google"


def _where(platform: str, market: Market) -> dict:
    return {
        "platform": platform,
        "location_code": market.location_code,
        "language_code": market.language_code,
    }


def _domain(domain: str, search_filter: str = "include") -> dict:
    return {"domain": domain, "search_filter": search_filter, "include_subdomains": True}


def _totals(brand: str, competitors: list[str], platform: str, market: Market) -> Call:
    if not competitors:
        return Call(TARGET_PATH, {"target": [_domain(brand)], **_where(platform, market)}, "totals", platform)
    targets = [{"key": d, "target": [_domain(d)]} for d in [brand, *competitors]]
    return Call(MULTI_TARGET_PATH, {"targets": targets, **_where(platform, market)}, "totals", platform)


def _questions(include: list[str], exclude: list[str], platform: str, market: Market) -> dict:
    target = [_domain(d) for d in include] + [_domain(d, "exclude") for d in exclude]
    return {
        "target": target,
        **_where(platform, market),
        "order_by": ["ai_search_volume,desc"],
        "limit": QUESTION_LIMIT,
    }


def platform_calls(brand: str, competitors: list[str], platform: str, market: Market) -> list[Call]:
    """Totals, the brand's questions and the gap questions for one platform. No
    competitors means no gap call."""
    calls = [
        _totals(brand, competitors, platform, market),
        Call(SEARCH_PATH, _questions([brand], [], platform, market), "brand", platform),
    ]
    if competitors:
        calls.append(Call(SEARCH_PATH, _questions(competitors, [brand], platform, market), "gap", platform))
    return calls


def build_calls(brand: str, competitors: list[str], market: Market) -> list[Call]:
    """ChatGPT (US English, the only market it covers) and Google AI Overviews in the
    brand's market. In the US both platforms share one set of calls."""
    rivals = [c for c in dict.fromkeys(competitors) if c and c != brand][:MAX_COMPETITORS]
    if market.code == CHATGPT_MARKET.code:
        return [_with_both(c) for c in platform_calls(brand, rivals, "chat_gpt", market)]
    return platform_calls(brand, rivals, "chat_gpt", CHATGPT_MARKET) + platform_calls(
        brand, rivals, "google", market
    )


def _with_both(call: Call) -> Call:
    """In the US one call covers both platforms: omitting platform returns both."""
    body = {k: v for k, v in call.body.items() if k != "platform"}
    return Call(call.path, body, call.purpose, "all")
