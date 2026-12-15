"""Score an analysis: read its inputs from the database, run the pure engine, save it.

Safe to call again at any time (an upsert keyed by run): the pipeline scores once
the AI answers are in and again when competitors arrive, so share of voice fills
in without delaying the first score."""

from __future__ import annotations

from ..models import AnalysisRun, RunScore
from .score_engine import ScoreInputs, compute_score


def score_inputs(run: AnalysisRun) -> ScoreInputs:
    """The score's inputs: the Overview KPIs over the last 30 days (services/prompt_kpis.py),
    so the score and the KPI cards always agree."""
    from .prompt_kpis import DEFAULT_DAYS, prompt_kpis, window_for_days

    k = prompt_kpis(run, window_for_days(DEFAULT_DAYS))
    return ScoreInputs(
        ai_visibility=k["ai_visibility"]["value"],
        share_of_voice=k["competitive_share_of_voice"]["value"],
        citation_share=k["citation_share"]["value"],
        sentiment=k["sentiment"]["value"],
        naming_answers=k["answers"]["naming"],
        competitors=run.competitors.count(),
    )


def save_run_score(run: AnalysisRun) -> RunScore:
    """Compute and store (or replace) the run's score snapshot."""
    result = compute_score(score_inputs(run))
    score, _ = RunScore.objects.update_or_create(
        analysis_run=run,
        defaults={
            "value": result["value"],
            "version": result["version"],
            "used": result["used"],
            "left_out": result["left_out"],
            "weights": result["weights"],
        },
    )
    return score


def score_payload(run: AnalysisRun) -> dict:
    """The score for the API: the saved snapshot, or computed live when there is none yet."""
    saved = RunScore.objects.filter(analysis_run=run).first()
    if saved is not None:
        return {
            "value": saved.value,
            "version": saved.version,
            "used": saved.used,
            "left_out": saved.left_out,
            "weights": saved.weights,
        }
    return compute_score(score_inputs(run))
