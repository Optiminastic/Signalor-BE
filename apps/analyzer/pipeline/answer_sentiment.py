"""How an AI answer portrays the brand, read by a model.

The Sentiment KPI averages these labels, so it is only as good as they are. The old
check counted words like "best" and "recommend" near the first mention and defaulted to
neutral: nearly every answer came out neutral (the card sat at 50) and "I wouldn't
recommend X" read as positive. A cheap model reads the answer instead, judging the
brand only and not the competitors named beside it.

When the tone cannot be read (the model finds none, or the call fails) the answer is saved
as not identified, never guessed from keywords. The Sentiment KPI counts it as 0.
"""

from __future__ import annotations

import logging
from typing import Literal

from pydantic import BaseModel

logger = logging.getLogger("apps")

PROMPT_NAME = "answer_sentiment"
# Saved on an answer that names the brand but whose tone could not be read.
NOT_IDENTIFIED = ""
# The reply is one label and a short reason, but the model may think first and that counts
# too: at 120 many replies came back empty or cut off, and were saved as not identified.
MAX_TOKENS = 1000
# Answers are stored cut to 3000 characters; a longer text adds cost, not signal.
MAX_ANSWER_CHARS = 3000


class SentimentVerdict(BaseModel):
    sentiment: Literal["positive", "neutral", "negative", "not_identified"]
    reason: str = ""


def classify(answer_text: str, brand_name: str, aliases: list[str]) -> str | None:
    """The answer's stance toward the brand, ``NOT_IDENTIFIED`` when it shows none.

    ``None`` means no verdict: an empty answer, or the model call failed.
    """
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
    if verdict is None:
        return None
    return NOT_IDENTIFIED if verdict.sentiment == "not_identified" else verdict.sentiment


def sentiment_for(answer_text: str, brand_name: str, aliases: list[str]) -> str:
    """The model's label, or ``NOT_IDENTIFIED`` when it cannot be had."""
    try:
        label = classify(answer_text, brand_name, aliases)
    except Exception:
        logger.warning("answer sentiment call failed; saved as not identified", exc_info=True)
        return NOT_IDENTIFIED
    return label or NOT_IDENTIFIED
