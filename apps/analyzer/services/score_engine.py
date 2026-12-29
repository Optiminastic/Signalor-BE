"""The Signalor score: one 0-100 number from what AI engines say about a brand.

Pure: inputs in, score out. No database, no network, so every rule is unit-tested
and the same inputs always give the same score. Plan:
docs/implementation/ANALYSIS_PIPELINE_PLAN.md ("Score engine").

Rules:
- score = sum(weight x value) / sum(weights of the inputs that are available)
- an input that cannot be measured is LEFT OUT (its weight shared by the others),
  never counted as zero
- share of voice needs at least one measured competitor (otherwise it is a
  meaningless 100%)
- sentiment needs MIN_SENTIMENT_MENTIONS answers that name the brand; it runs -100 to 100,
  and a value below 0 counts as 0 so the score stays 0-100
- nothing measurable at all gives None ("not enough data"), never 0
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

SCORE_VERSION = 1
WEIGHTS: dict[str, float] = {
    "share_of_voice": 0.30,
    "citation_share": 0.25,
    "ai_visibility": 0.25,
    "sentiment": 0.20,
}
MIN_SENTIMENT_MENTIONS = 3

LEFT_OUT_NOT_MEASURED = "not_measured"
LEFT_OUT_NO_COMPETITORS = "no_competitors"
LEFT_OUT_FEW_MENTIONS = "too_few_mentions"


@dataclass(frozen=True)
class ScoreInputs:
    ai_visibility: float | None
    share_of_voice: float | None
    citation_share: float | None
    sentiment: float | None
    naming_answers: int  # answers that name the brand
    competitors: int  # competitors measured in this analysis


def _round(x: float) -> float:
    """Half-up to one decimal, like the dashboard."""
    return float(Decimal(str(x)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _usable(inputs: ScoreInputs) -> tuple[dict[str, float], dict[str, str]]:
    """The inputs that count, and why each of the others was left out."""
    raw = {
        "ai_visibility": inputs.ai_visibility,
        "share_of_voice": inputs.share_of_voice,
        "citation_share": inputs.citation_share,
        "sentiment": inputs.sentiment,
    }
    used: dict[str, float] = {}
    left_out: dict[str, str] = {}
    for name, value in raw.items():
        if value is None:
            left_out[name] = LEFT_OUT_NOT_MEASURED
        elif name == "share_of_voice" and inputs.competitors < 1:
            left_out[name] = LEFT_OUT_NO_COMPETITORS
        elif name == "sentiment" and inputs.naming_answers < MIN_SENTIMENT_MENTIONS:
            left_out[name] = LEFT_OUT_FEW_MENTIONS
        elif name == "sentiment":
            used[name] = max(0.0, float(value))
        else:
            used[name] = float(value)
    return used, left_out


def compute_score(inputs: ScoreInputs) -> dict:
    """{value, version, used, left_out, weights}. value is None when nothing is measurable."""
    used, left_out = _usable(inputs)
    total_weight = sum(WEIGHTS[name] for name in used)
    value = None
    if total_weight > 0:
        value = _round(sum(WEIGHTS[name] * v for name, v in used.items()) / total_weight)
    return {
        "value": value,
        "version": SCORE_VERSION,
        "used": used,
        "left_out": left_out,
        "weights": dict(WEIGHTS),
    }
