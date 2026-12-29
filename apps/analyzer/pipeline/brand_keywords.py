"""Google search keywords to suggest to a brand during onboarding.

Mirrors ``generate_brand_prompts``: the same brand context and the same cache
scoping, with its own prompt (``brand_keywords``). The keywords a customer keeps
are tracked weekly by the Growth Agent's rank tracker.
"""

from __future__ import annotations

import logging
from urllib.parse import urlparse

from .prompt_tracker import brand_context

logger = logging.getLogger("apps")

MAX_KEYWORD_WORDS = 6
MAX_KEYWORD_LENGTH = 120  # BrandKeyword.keyword max_length
MAX_SAVED_KEYWORDS = 25  # the Growth Agent tracker's own cap


def normalize_keywords(raw: list) -> list[str]:
    """Lower-cased, single-spaced, de-duplicated keywords, at most MAX_SAVED_KEYWORDS."""
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw:
        keyword = " ".join(str(item).lower().split())
        if keyword and len(keyword) <= MAX_KEYWORD_LENGTH and keyword not in seen:
            seen.add(keyword)
            cleaned.append(keyword)
    return cleaned[:MAX_SAVED_KEYWORDS]


def clean_keywords(raw: list[str], brand_name: str) -> list[str]:
    """Suggestions worth showing: no keyword that names the brand, no sentences.

    A keyword that contains the brand's own name measures nothing: the brand
    always ranks for it. Over-long entries are sentences, not search phrases.
    (An owner may still type a branded keyword themselves; that is their call.)
    """
    brand = (brand_name or "").strip().lower()
    return [
        keyword
        for keyword in normalize_keywords(raw)
        if len(keyword.split()) <= MAX_KEYWORD_WORDS and not (brand and brand in keyword)
    ]


def generate_brand_keywords(
    brand_name: str,
    brand_url: str,
    count: int = 10,
    brand_card: str | None = None,
    cache_org=None,
    **facts,
) -> list[str]:
    """Ask the model for keywords this brand should rank for; [] when it cannot.

    ``facts`` are the optional brand details ``brand_context`` accepts (industry,
    page_content, meta_description, products, location, country). There is no
    generic fallback: keywords the model could not ground in the brand would be
    tracked as if they were the brand's own.
    """
    from apps.analyzer.prompts import render
    from core.llm.structured import ask_structured

    from .schemas import KeywordList

    prompt = render(
        "brand_keywords",
        count=count,
        context=brand_context(brand_name, brand_url, **facts),
        brand_name=brand_name,
    )
    # Partition the cache by domain, as brand prompts do: otherwise two brands
    # whose requests embed close together are served each other's keywords.
    cache_host = (urlparse(brand_url).hostname or brand_url or "").lower().removeprefix("www.")
    result = ask_structured(
        prompt,
        KeywordList,
        tier="cheap",
        purpose="Generate Brand Keywords",
        max_tokens=600,
        system=brand_card or None,
        cache=True,
        cache_org=cache_org,
        cache_scope=cache_host,
    )
    if result is None:
        logger.warning("Keyword generation failed for %s", brand_url)
        return []
    return clean_keywords([str(k) for k in result.root], brand_name)[:count]
