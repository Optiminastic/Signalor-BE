"""
Head keywords for tracked prompts.

Buyers ask AI engines whole questions ("What is the best CRM for a ten person
agency in London?"), but Google Ads only prices short terms. The head keyword is
the short term that carries the same demand ("crm for agencies"), so its search
volume stands for the prompt's topic.

Fail-soft by design: a failed model call returns no keywords and the caller
falls back to leaving the prompt unpriced.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from core.llm.structured import ask_structured

PURPOSE = "prompt_head_keyword"

# Google Ads takes at most ten words (see dataforseo.KEYWORD_MAX_WORDS); a head
# keyword is meant to be much shorter, so this keeps it well inside the limit.
MAX_KEYWORD_WORDS = 6
MAX_KEYWORD_CHARS = 60
MAX_TOKENS = 1500


class HeadKeyword(BaseModel):
    index: int
    keyword: str = Field(max_length=200)


class HeadKeywordPlan(BaseModel):
    keywords: list[HeadKeyword] = []


def _clean(keyword: str) -> str | None:
    text = " ".join(keyword.lower().split())
    if not text or len(text) > MAX_KEYWORD_CHARS or len(text.split()) > MAX_KEYWORD_WORDS:
        return None
    return text


def _ask(prompts: list[str]) -> HeadKeywordPlan | None:
    listed = "\n".join(f"[{i}] {p}" for i, p in enumerate(prompts))
    return ask_structured(
        "These are questions buyers ask AI assistants. For each, give the short search term "
        f"(at most {MAX_KEYWORD_WORDS} words) that someone would type into Google about the same "
        "topic. Keep the product or service and the audience; drop filler words, locations and "
        "numbers. Use each index once.\n\n"
        f"QUESTIONS:\n{listed}",
        HeadKeywordPlan,
        tier="cheap",
        max_tokens=MAX_TOKENS,
        purpose=PURPOSE,
    )


def head_keywords(prompts: list[str]) -> dict[str, str]:
    """{prompt: head keyword} for the prompts the model gave a usable keyword."""
    if not prompts:
        return {}
    plan = _ask(prompts)
    if plan is None:
        return {}
    found: dict[str, str] = {}
    for item in plan.keywords:
        if not 0 <= item.index < len(prompts):
            continue
        keyword = _clean(item.keyword)
        if keyword and prompts[item.index] not in found:
            found[prompts[item.index]] = keyword
    return found
