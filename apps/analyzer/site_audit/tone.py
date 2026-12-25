"""How each answer that names the brand portrays it (the Sentiment KPI).

The Site Audit rates no sentiment, so its answers were all saved as "neutral" and the
card sat at 50. They get the check prompt re-runs use (pipeline/answer_sentiment.py):
a model reads the answer, with the keyword label as the fallback.
"""

from __future__ import annotations

import contextvars
from concurrent.futures import ThreadPoolExecutor

from ..models import AnalysisRun
from ..pipeline.ai_visibility import _analyze_mention_quality, _build_brand_aliases
from ..pipeline.answer_sentiment import sentiment_for
from ..services.prompt_kpis import NOT_IDENTIFIED_POINTS, SENTIMENT_POINTS

WORKERS = 8

# (prompt, engine) -> "positive" | "neutral" | "negative"
Tones = dict[tuple[str, str], str]


def answer_tones(run: AnalysisRun, brand: str, prompts: list[dict]) -> Tones:
    """The tone of every answer that names the brand. One model call each, side by side."""
    brand = brand or run.url
    aliases = _build_brand_aliases(brand, run.url)

    def read(text: str) -> str:
        keyword = _analyze_mention_quality(text, aliases).get("sentiment", "neutral")
        return sentiment_for(text, brand, aliases, fallback=keyword)

    naming = {
        (item["prompt"], answer["engine"]): answer["text"]
        for item in prompts
        for answer in item["answers"]
        if answer["position"] and answer["text"]
    }
    with ThreadPoolExecutor(max_workers=WORKERS) as pool:
        # A copied context keeps each call's cost and usage on this analysis.
        jobs = {key: pool.submit(contextvars.copy_context().run, read, text) for key, text in naming.items()}
        return {key: job.result() for key, job in jobs.items()}


def with_sentiment(overview: dict, tones: Tones) -> dict:
    """The overview with its sentiment KPI (-100 to 100) filled in, so the score counts it."""
    if not tones:
        return overview
    score = round(sum(SENTIMENT_POINTS.get(t, NOT_IDENTIFIED_POINTS) for t in tones.values()) / len(tones), 1)
    return {**overview, "kpis": {**(overview.get("kpis") or {}), "sentiment": score}}
