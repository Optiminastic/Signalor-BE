"""The answers behind one analysis, and those of the analysis before it.

A re-analysis can move the brand's prompts, with every past answer, onto the new run
(tasks/analysis.py), or leave them on the old run and create new ones (Site Audit). So
"the analysis before" is read from the run's own older answers when it has them, else
from the brand's previous completed run. Either way the comparison lasts until the next
analysis.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ..models import AnalysisRun, PromptResult
from .overview_kpis import previous_run


@dataclass(frozen=True)
class AnalysisAnswers:
    """PromptResult ids, one per prompt and engine."""

    current: list[int] = field(default_factory=list)
    previous: list[int] = field(default_factory=list)


def _latest(rows: list[dict]) -> list[int]:
    """The newest answer per prompt and engine; ``rows`` are oldest first."""
    return list({(r["prompt_track_id"], r["engine"]): r["id"] for r in rows}.values())


def _rows(run: AnalysisRun) -> list[dict]:
    return list(
        PromptResult.objects.filter(prompt_track__analysis_run=run, prompt_track__deleted_at__isnull=True)
        .exclude(response_text="")
        .order_by("checked_at", "id")
        .values("id", "prompt_track_id", "engine", "checked_at")
    )


def analysis_answers(run: AnalysisRun) -> AnalysisAnswers:
    rows = _rows(run)
    older = [r for r in rows if r["checked_at"] < run.created_at]
    if older and len(older) < len(rows):
        return AnalysisAnswers(current=_latest(rows), previous=_latest(older))
    before = previous_run(run)
    return AnalysisAnswers(current=_latest(rows), previous=_latest(_rows(before)) if before else [])
