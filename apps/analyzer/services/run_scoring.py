"""Score an analysis: read its inputs from the database, run the pure engine, save it.

Safe to call again at any time (an upsert keyed by run): the pipeline scores once
the AI answers are in and again when competitors arrive, so share of voice fills
in without delaying the first score."""

from __future__ import annotations

from ..models import AnalysisRun, PromptResult, RunScore
from .overview_kpis import answer_kpis
from .score_engine import ScoreInputs, compute_score


def score_inputs(run: AnalysisRun) -> ScoreInputs:
    kpis = answer_kpis(run)
    naming = PromptResult.objects.filter(
        prompt_track__analysis_run=run, prompt_track__deleted_at__isnull=True, brand_mentioned=True
    ).count()
    return ScoreInputs(
        ai_visibility=kpis["visibility"],
        share_of_voice=kpis["sov"],
        citation_share=kpis["citations"],
        sentiment=kpis["sentiment"],
        naming_answers=naming,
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
