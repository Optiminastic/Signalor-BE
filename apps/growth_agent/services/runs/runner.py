"""
Runs one queued agent run end to end.

1. Claim: ``queued`` -> ``running`` under ``select_for_update(skip_locked)``, so two
   workers given the same run (a re-dispatch, a duplicate message) run it once.
2. Drive the shared loop with the routine's policy and budget. Every tool call is
   written as an ``AgentRunStep`` as it happens, so a crash leaves a true trail.
3. Verify: tasks the run says it added must exist in the brand's open plan; if
   not, the run ends as ``needs_review`` instead of claiming success.
4. Finalize: status, stop reason, spend and summary, plus one Activity entry.
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from core.llm import usage

from ...models import AgentActionLog
from ...models_runs import AgentRun, AgentRunStep
from ..agent.budget import Budget, StopReason
from ..agent.loop import LoopConfig, LoopOutcome, StepRecord, drive
from ..agent.model import ModelClient, OpenRouterModel
from ..agent.plan_tools import tasks_exist
from ..agent.results import render
from . import context
from .routines import spec_for_program

logger = logging.getLogger("apps")

RUN_FINISHED = "agent_run_finished"
PURPOSE = "growth-run"
MAX_ARGUMENT_CHARS = 500
PREVIEW_CHARS = 500
SECRET_KEYS = re.compile(r"(password|secret|token|api[_-]?key|authorization)", re.IGNORECASE)
REDACTED = "[redacted]"
CRASHED = "The run stopped because of an internal error."
STOPPED_AT_LIMIT = (StopReason.STEPS, StopReason.COST, StopReason.TIME, StopReason.REFUSALS)


def _claim(run_id: int) -> AgentRun | None:
    with transaction.atomic():
        run = (
            AgentRun.objects.select_for_update(skip_locked=True)
            .select_related("program__organization")
            .filter(pk=run_id, status=AgentRun.Status.QUEUED)
            .first()
        )
        if run is None:
            return None
        run.status = AgentRun.Status.RUNNING
        run.started_at = timezone.now()
        run.save(update_fields=["status", "started_at", "updated_at"])
    return run


def _safe_arguments(arguments: dict) -> dict:
    """What is stored for a step: secrets never, long values shortened."""
    safe = {}
    for key, value in arguments.items():
        if SECRET_KEYS.search(str(key)):
            safe[key] = REDACTED
        elif isinstance(value, str):
            safe[key] = value[:MAX_ARGUMENT_CHARS]
        else:
            safe[key] = value
    return safe


def _step_saver(run: AgentRun) -> Callable[[StepRecord], None]:
    def save(step: StepRecord) -> None:
        verdict = AgentRunStep.Verdict.RAN if step.result.ok else AgentRunStep.Verdict.FAILED
        AgentRunStep.objects.create(
            run=run,
            index=step.index,
            tool=step.tool[:60],
            kind=step.kind,
            arguments=_safe_arguments(step.arguments),
            verdict=verdict if step.ran else AgentRunStep.Verdict.REFUSED,
            failure=str(step.result.failure or ""),
            result_preview=render(step.result)[:PREVIEW_CHARS],
            duration_ms=step.duration_ms,
        )

    return save


def _status_for(run: AgentRun, outcome: LoopOutcome) -> str:
    if outcome.stop == StopReason.MODEL_ERROR:
        return AgentRun.Status.FAILED
    if not tasks_exist(run.program, outcome.changed):
        return AgentRun.Status.NEEDS_REVIEW
    if outcome.stop in STOPPED_AT_LIMIT:
        return AgentRun.Status.STOPPED
    return AgentRun.Status.SUCCEEDED


def _finalize(run: AgentRun, status: str, outcome: LoopOutcome | None, error: str = "") -> None:
    run.status = status
    run.finished_at = timezone.now()
    run.error = error[:300]
    if outcome is not None:
        run.stop_reason = str(outcome.stop)
        run.summary = outcome.text[:2000]
        run.steps = outcome.spend.steps
        run.prompt_tokens = outcome.spend.prompt_tokens
        run.completion_tokens = outcome.spend.completion_tokens
        run.cost_usd = Decimal(str(round(outcome.spend.cost_usd, 5)))
        run.changed_task_ids = list(dict.fromkeys(outcome.changed))
    run.save()
    _log(run)


def _log(run: AgentRun) -> None:
    from ..execution import audit  # noqa: PLC0415  (audit imports the models layer)

    outcome = (
        AgentActionLog.Outcome.SUCCEEDED
        if run.status == AgentRun.Status.SUCCEEDED
        else AgentActionLog.Outcome.FAILED
    )
    detail = {
        "run_id": run.id,
        "routine": run.routine_key,
        "status": run.status,
        "added": len(run.changed_task_ids),
    }
    audit.record(run.program, None, RUN_FINISHED, outcome, detail)


def _drive(run: AgentRun, model: ModelClient, today: date, clock: Callable[[], float]) -> LoopOutcome:
    spec = spec_for_program(run.program, run.routine_key)
    if spec is None:
        raise LookupError(f"unknown routine {run.routine_key}")
    budget = Budget(run.max_steps, float(run.max_cost_usd), float(run.max_seconds))
    config = LoopConfig(policy=spec.policy, budget=budget, finish_tool=True)
    messages = context.messages_for(run.program, spec, today)
    owner = run.program.organization.owner_email
    with usage.attributed(owner, feature=PURPOSE):
        return drive(run.program, messages, model, config, on_step=_step_saver(run), clock=clock)


def execute(
    run_id: int,
    *,
    model: ModelClient | None = None,
    today: date | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> AgentRun | None:
    """Runs a queued run. None when another worker has it or it is no longer queued."""
    run = _claim(run_id)
    if run is None:
        return None
    try:
        outcome = _drive(
            run, model or OpenRouterModel(purpose=PURPOSE), today or timezone.now().date(), clock
        )
    except Exception:  # noqa: BLE001 - a crash must still leave the run in a final state
        logger.exception("growth agent run %s crashed", run_id)
        _finalize(run, AgentRun.Status.FAILED, None, CRASHED)
        return run
    _finalize(run, _status_for(run, outcome), outcome)
    return run
