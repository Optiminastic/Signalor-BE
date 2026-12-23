"""How an AI answer portrays the brand, read by a model.

The Sentiment KPI averages these labels, so it is only as good as they are. The old
check counted words like "best" and "recommend" near the first mention and defaulted to
neutral: nearly every answer came out neutral (the card sat at 50) and "I wouldn't
recommend X" read as positive. A cheap model reads the answer instead, judging the
brand only and not the competitors named beside it.

Fail-soft: when the model call fails the caller keeps the keyword label, so an outage
degrades the label rather than blanking the card.
"""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import BaseModel

logger = logging.getLogger("apps")

PROMPT_NAME = "answer_sentiment"
LABELS = ("positive", "neutral", "negative")
# One label, one short reason: a few tokens each.
MAX_TOKENS = 120
# Answers are stored cut to 3000 characters; a longer text adds cost, not signal.
MAX_ANSWER_CHARS = 3000


class SentimentVerdict(BaseModel):
    sentiment: Literal["positive", "neutral", "negative"]
    reason: str = ""


def classify(answer_text: str, brand_name: str, aliases: list[str]) -> str | None:
    """The answer's stance toward the brand, or ``None`` when it cannot be judged."""
    text = (answer_text or "").strip()
    if not text:
        return None
    from core.llm.structured import ask_structured

    from ..prompts import render

    prompt = render(
        PROMPT_NAME,
        brand_name=brand_name,
        aliases=", ".join(aliases),
        answer=text[:MAX_ANSWER_CHARS],
    )
    verdict = ask_structured(
        prompt,
        SentimentVerdict,
        tier="cheap",
        purpose=PROMPT_NAME,
        max_tokens=MAX_TOKENS,
        temperature=0.0,
    )
    return verdict.sentiment if verdict else None


def sentiment_for(answer_text: str, brand_name: str, aliases: list[str], *, fallback: str) -> str:
    """The model's label, or ``fallback`` (the keyword label) when it cannot be had."""
    try:
        label = classify(answer_text, brand_name, aliases)
    except Exception:
        logger.warning("answer sentiment call failed; keeping the keyword label", exc_info=True)
        return fallback
    return label or fallback
