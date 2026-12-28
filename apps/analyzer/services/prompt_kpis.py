"""Overview KPIs from the live prompt-tracking data: the single source of truth.

Every KPI is computed from the brand's tracked AI answers inside the active date
range and AI-engine filter. The change on each KPI compares the SAME prompts over
the previous period of equal length (e.g. last 30 days vs the 30 days before).

Every tab that shows visibility, share of voice, citation share or the leaderboard
reads it from here, so the same brand never sees two different numbers.

Formulas (each AI answer = one tracked prompt on one of the four AI engines; an engine that
returned nothing is skipped, and a prompt run again counts once per engine, its latest answer):
- AI visibility = answers that mention the brand / answers run x 100
- Leaderboard = the same visibility for the brand and for each tracked competitor
- Share of voice = answers mentioning the brand / (answers mentioning the brand +
  answers mentioning each tracked competitor, summed) x 100
- Citation share = cited sources on the brand's site / all cited sources x 100
- Sentiment = mean polarity of the answers that mention the brand, -100 to 100
  (positive 100, neutral 50, not identified 0, negative -100)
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
from .own_brand import is_own_brand

DEFAULT_DAYS = 30
MAX_DAYS = 365
SENTIMENT_POINTS = {"positive": 100.0, "neutral": 50.0, "negative": -100.0}
# An answer whose tone was not identified (no label) counts as 0.
NOT_IDENTIFIED_POINTS = 0.0
# PromptResult engines that are not AI answers: the Site Audit stores a Google search
# row per prompt (brand in the top 10), which would otherwise inflate visibility.
NON_AI_ENGINES = ("google", "bing")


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


def _answers(track_ids: list[int], window: Window, engines: list[str] | None) -> list[dict]:
    """The latest answer from each engine to each prompt in the window. Running one prompt
    again replaces its answers, so it never weighs more than the other prompts."""
    qs = PromptResult.objects.filter(
        prompt_track_id__in=track_ids, checked_at__gte=window.start, checked_at__lt=window.end
    )
    qs = qs.exclude(response_text="").exclude(engine__in=NON_AI_ENGINES)
    if engines:
        qs = qs.filter(engine__in=engines)
    rows = qs.order_by("checked_at", "id").values(
        "id", "prompt_track_id", "engine", "brand_mentioned", "sentiment", "response_text"
    )
    return list({(r["prompt_track_id"], r["engine"]): r for r in rows}.values())


def latest_answers(track_ids: list[int], window: Window) -> list[dict]:
    """The answers the KPIs count in the window, one per prompt and engine."""
    return _answers(track_ids, window, None)


def latest_answer_ids(run: AnalysisRun, window: Window) -> list[int]:
    """The answers the KPIs count in the window, for pages that list what is behind them."""
    track_ids = list(run.prompt_tracks.filter(deleted_at__isnull=True).values_list("id", flat=True))
    return [a["id"] for a in _answers(track_ids, window, None)]


def _competitors(run: AnalysisRun) -> list[tuple[str, str, list[str]]]:
    """Each tracked competitor as (name, url, aliases used to spot it in an answer).
    A competitor that is the brand itself (its own site) is left out, so it is never
    scored against itself."""
    return [
        (c.name or "", c.url or "", _build_brand_aliases(c.name or "", c.url or ""))
        for c in run.competitors.all()
        if not is_own_brand(c.name or "", c.url or "", run.brand_name or "", run.url or "")
    ]


def _naming(answers: list[dict], aliases: list[str]) -> int:
    """Answers that mention one competitor."""
    return sum(1 for a in answers if a["response_text"] and _match_brand(aliases, a["response_text"])[0])


def _competitor_mentions(answers: list[dict], competitors: list[list[str]]) -> int:
    """Answers that mention each competitor, summed over competitors."""
    return sum(_naming(answers, aliases) for aliases in competitors)


def _citation_share(answer_ids: list[int]) -> float | None:
    """Cited sources on the brand's site / all cited sources (the Citations tab's rule)."""
    cites = PromptCitation.objects.filter(prompt_result_id__in=answer_ids).exclude(domain="")
    return _pct(cites.filter(is_brand=True).count(), cites.count())


def _cited_answers(answer_ids: list[int]) -> int:
    """How many of these answers cite at least one page on the brand's own site."""
    if not answer_ids:
        return 0
    return (
        PromptCitation.objects.filter(prompt_result_id__in=answer_ids, is_brand=True)
        .values("prompt_result_id")
        .distinct()
        .count()
    )


def _board_row(name: str, url: str, *, is_you: bool, naming: int, answers: int) -> dict:
    """One leaderboard row. ``naming`` and ``answers`` are the counts behind ``visibility``, so
    a reader can check the percentage (and so a ranking can be explained) from the row alone."""
    return {
        "name": name,
        "url": url,
        "is_you": is_you,
        "visibility": _pct(naming, answers),
        "naming": naming,
        "answers": answers,
    }


def leaderboard(run: AnalysisRun, answers: list[dict], competitors=None) -> list[dict]:
    """The brand and each tracked competitor by AI visibility over the same answers.

    The ranking rule is only this: AI visibility, the answers that name the brand over all the
    tracked answers, highest first. Share of voice never changes the order. Every brand is
    scored on the same answers, so comparing the counts is comparing the percentages, without
    the rounding in them. A tie has no favourite (your own brand is not placed first for being
    yours); tied brands are listed by name.
    """
    rivals = competitors if competitors is not None else _competitors(run)
    total = len(answers)
    rows = [
        _board_row(
            run.brand_name or run.url,
            run.url,
            is_you=True,
            naming=sum(1 for a in answers if a["brand_mentioned"]),
            answers=total,
        )
    ]
    rows += [
        _board_row(name, url, is_you=False, naming=_naming(answers, aliases), answers=total)
        for name, url, aliases in rivals
    ]
    return sorted(rows, key=lambda r: (-r["naming"], r["name"].lower()))


def _sentiment_score(naming: list[dict], *, measured: bool) -> float | None:
    """Mean tone of the answers that name the brand, -100 to 100 (50 is neutral).

    Answers were measured but none names the brand: a neutral 0, there being nothing said
    about it to score. With no answers at all there is nothing measured, so None. The score
    leaves a 0 like this out anyway (it needs MIN_SENTIMENT_MENTIONS naming answers).
    """
    if naming:
        return _round(
            sum(SENTIMENT_POINTS.get(a["sentiment"], NOT_IDENTIFIED_POINTS) for a in naming) / len(naming)
        )
    return 0.0 if measured else None


def kpis_for(answers: list[dict], competitors: list[list[str]]) -> dict:
    """The four answer KPIs for one set of answers (pure apart from the citation lookup)."""
    naming = [a for a in answers if a["brand_mentioned"]]
    rival = _competitor_mentions(answers, competitors)
    competitive = _pct(len(naming), len(naming) + rival) if (naming or rival) else None
    sentiment = _sentiment_score(naming, measured=bool(answers))
    return {
        "ai_visibility": _pct(len(naming), len(answers)),
        # The brand's mentions among everyone's: the number the Overview leaderboard shows
        # beside each brand. With answers but no mention of anyone it is a measured zero.
        "share_of_voice": competitive if competitive is not None else _pct(0, len(answers)),
        # Same figure, but null when nobody is mentioned (the score leaves the input out).
        "competitive_share_of_voice": competitive,
        "citation_share": _citation_share([a["id"] for a in answers]) if answers else None,
        "sentiment": sentiment,
        "answers": len(answers),
        "naming_answers": len(naming),
        "naming_cited": _cited_answers([a["id"] for a in naming]),
        "competitor_mentions": rival,
    }


def _kpi(now: float | None, before: float | None, unit: str) -> dict:
    change = _round(now - before) if now is not None and before is not None else None
    return {"value": now, "previous": before if now is not None else None, "change": change, "unit": unit}


def visibility_kpi(run: AnalysisRun, window: Window) -> dict:
    """Only the AI visibility of ``prompt_kpis``, for lists of many brands."""
    track_ids = list(run.prompt_tracks.filter(deleted_at__isnull=True).values_list("id", flat=True))
    now, before = (
        kpis_for(_answers(track_ids, w, None), [])["ai_visibility"] for w in (window, window.previous())
    )
    return _kpi(now, before, "%")


def visibility_trend(run: AnalysisRun, window: Window, weeks: int = 8) -> list[dict]:
    """AI visibility as it stood at the end of each past week, by the same rule as
    ``visibility_kpi``, so the last point equals it. Weeks without answers are left out."""
    length = window.end - window.start
    ends = [window.end - timedelta(weeks=n) for n in range(weeks - 1, -1, -1)]
    rows = list(
        PromptResult.objects.filter(
            prompt_track__analysis_run=run,
            prompt_track__deleted_at__isnull=True,
            checked_at__gte=ends[0] - length,
            checked_at__lt=window.end,
        )
        .exclude(response_text="")
        .exclude(engine__in=NON_AI_ENGINES)
        .order_by("checked_at", "id")
        .values_list("prompt_track_id", "engine", "checked_at", "brand_mentioned")
    )
    points = []
    for end in ends:
        latest = {(p, e): named for p, e, at, named in rows if end - length <= at < end}
        value = _pct(sum(latest.values()), len(latest))
        if value is not None:
            points.append({"date": end.date().isoformat(), "value": value})
    return points


def prompt_kpis(run: AnalysisRun, window: Window, engines: list[str] | None = None) -> dict:
    """The Overview KPIs for the brand's tracked prompts, with period-over-period change."""
    track_ids = list(run.prompt_tracks.filter(deleted_at__isnull=True).values_list("id", flat=True))
    rivals = _competitors(run)
    competitors = [aliases for _, _, aliases in rivals]
    answers = _answers(track_ids, window, engines)
    now = kpis_for(answers, competitors)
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
            # Of the answers naming the brand, those that also cite its site.
            "naming_cited": now["naming_cited"],
        },
        "ai_visibility": _kpi(now["ai_visibility"], before["ai_visibility"], "%"),
        "share_of_voice": _kpi(now["share_of_voice"], before["share_of_voice"], "%"),
        "competitive_share_of_voice": _kpi(
            now["competitive_share_of_voice"], before["competitive_share_of_voice"], "%"
        ),
        "citation_share": _kpi(now["citation_share"], before["citation_share"], "%"),
        "sentiment": _kpi(now["sentiment"], before["sentiment"], "-100 to 100"),
        "ai_traffic": ai_traffic(run),
        "leaderboard": leaderboard(run, answers, rivals),
    }
