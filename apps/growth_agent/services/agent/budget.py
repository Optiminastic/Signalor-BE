"""
Step, cost and time limits for one agent loop, and why a loop stopped.

Pure: the clock is passed in, so limits are tested without waiting.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class StopReason(StrEnum):
    FINISHED = "finished"  # the model answered or called finish
    STEPS = "steps"
    COST = "cost"
    TIME = "time"
    MODEL_ERROR = "model_error"
    REFUSALS = "refusals"  # the model kept asking for tools it may not use


@dataclass(frozen=True)
class Budget:
    max_steps: int  # model turns
    max_cost_usd: float
    max_seconds: float


@dataclass
class Spend:
    started_at: float
    steps: int = 0
    cost_usd: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0

    def add(self, *, cost_usd: float, prompt_tokens: int, completion_tokens: int) -> None:
        self.steps += 1
        self.cost_usd += cost_usd
        self.prompt_tokens += prompt_tokens
        self.completion_tokens += completion_tokens


def exceeded(budget: Budget, spend: Spend, now: float) -> StopReason | None:
    """The first limit that stops another model turn, or None."""
    if spend.steps >= budget.max_steps:
        return StopReason.STEPS
    if spend.cost_usd >= budget.max_cost_usd:
        return StopReason.COST
    if now - spend.started_at >= budget.max_seconds:
        return StopReason.TIME
    return None


def steps_left(budget: Budget, spend: Spend) -> int:
    return budget.max_steps - spend.steps
