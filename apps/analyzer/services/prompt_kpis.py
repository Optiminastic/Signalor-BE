"""Overview KPIs from the live prompt-tracking data: the single source of truth.

Every KPI is computed from the brand's tracked AI answers inside the active date
range and AI-engine filter. The change on each KPI compares the SAME prompts over
the previous period of equal length (e.g. last 30 days vs the 30 days before).

Formulas (each AI answer = one tracked prompt run on one engine):
- AI visibility = answers that mention the brand / answers run x 100
- Share of voice = answers mentioning the brand / (answers mentioning the brand +
  answers mentioning each tracked competitor, summed) x 100
- Citation share = answers citing the brand's site / all cited sources x 100
- Sentiment = mean polarity of the answers that mention the brand
  (positive 100, neutral 50, negative 0)
- AI traffic = GA4 referral sessions from the AI answer engines; "connect" when
  Google Analytics is not linked (never 0)
A KPI with nothing to measure is null, never 0.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal

from django.utils import timezone

from ..models import AnalysisRun, PromptCitation, PromptResult
from ..pipeline.ai_visibility import _build_brand_aliases, _match_brand
from .overview_kpis import ai_traffic

DEFAULT_DAYS = 30
MAX_DAYS = 365
SENTIMENT_POINTS = {"positive": 100.0, "neutral": 50.0, "negative": 0.0}


@dataclass(frozen=True)
class Window:
    start: datetime
    end: datetime

    def previous(self) -> Window:
        length = self.end - self.start
        return Window(self.start - length, self.start)


def window_for_days(days: int, now: datetime | None = None) -> Window:
    days = max(1, min(int(days), MAX_DAYS))
    end = now or timezone.now()
    return Window(end - timedelta(days=days), end)


def _round(x: float) -> float:
    return float(Decimal(str(x)).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))


def _pct(part: float, whole: float) -> float | None:
    return _round(part / whole * 100) if whole else None


def _answers(track_ids: list[int], window: Window, engines: list[str] | None):
    qs = PromptResult.objects.filter(
        prompt_track_id__in=track_ids, checked_at__gte=window.start, checked_at__lt=window.end
    )
    if engines:
        qs = qs.filter(engine__in=engines)
    return list(qs.values("id", "brand_mentioned", "sentiment", "response_text"))


def _competitor_aliases(run: AnalysisRun) -> list[list[str]]:
    return [_build_brand_aliases(c.name or "", c.url or "") for c in run.competitors.all()]


def _competitor_mentions(answers: list[dict], competitors: list[list[str]]) -> int:
    """Answers that mention each competitor, summed over competitors."""
    return sum(
        1
        for aliases in competitors
        for a in answers
        if a["response_text"] and _match_brand(aliases, a["response_text"])[0]
    )


def _citation_share(answer_ids: list[int]) -> float | None:
    cites = PromptCitation.objects.filter(prompt_result_id__in=answer_ids).exclude(domain="")
    citing_brand = cites.filter(is_brand=True).values("prompt_result_id").distinct().count()
    return _pct(citing_brand, cites.count())


def kpis_for(answers: list[dict], competitors: list[list[str]]) -> dict:
    """The four answer KPIs for one set of answers (pure apart from the citation lookup)."""
    naming = [a for a in answers if a["brand_mentioned"]]
    rival = _competitor_mentions(answers, competitors)
    sentiment = (
        _round(sum(SENTIMENT_POINTS.get(a["sentiment"], 50.0) for a in naming) / len(naming))
        if naming
        else None
    )
    return {
        "ai_visibility": _pct(len(naming), len(answers)),
        "share_of_voice": _pct(len(naming), len(naming) + rival) if (naming or rival) else None,
        "citation_share": _citation_share([a["id"] for a in answers]) if answers else None,
        "sentiment": sentiment,
        "answers": len(answers),
        "naming_answers": len(naming),
        "competitor_mentions": rival,
    }


def _kpi(now: float | None, before: float | None, unit: str) -> dict:
    change = _round(now - before) if now is not None and before is not None else None
    return {"value": now, "previous": before if now is not None else None, "change": change, "unit": unit}


def prompt_kpis(run: AnalysisRun, window: Window, engines: list[str] | None = None) -> dict:
    """The Overview KPIs for the brand's tracked prompts, with period-over-period change."""
    track_ids = list(run.prompt_tracks.filter(deleted_at__isnull=True).values_list("id", flat=True))
    competitors = _competitor_aliases(run)
    now = kpis_for(_answers(track_ids, window, engines), competitors)
    prev_window = window.previous()
    before = kpis_for(_answers(track_ids, prev_window, engines), competitors)
    return {
        "period": {"start": window.start.isoformat(), "end": window.end.isoformat()},
        "previous_period": {"start": prev_window.start.isoformat(), "end": prev_window.end.isoformat()},
        "engines": engines or "all",
        "prompts": len(track_ids),
        "answers": {
            "current": now["answers"],
            "previous": before["answers"],
            "naming": now["naming_answers"],
        },
        "ai_visibility": _kpi(now["ai_visibility"], before["ai_visibility"], "%"),
        "share_of_voice": _kpi(now["share_of_voice"], before["share_of_voice"], "%"),
        "citation_share": _kpi(now["citation_share"], before["citation_share"], "%"),
        "sentiment": _kpi(now["sentiment"], before["sentiment"], "0-100"),
        "ai_traffic": ai_traffic(run),
    }
