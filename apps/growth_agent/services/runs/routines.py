"""
The built-in routine catalogue, and each brand's routine rows.

A routine is a goal the agent works on by itself, with its own policy and budget.
Routines are code, not owner-written prompts: the owner can switch one on or off
and choose its day, never change what it is allowed to do.
"""

from __future__ import annotations

from dataclasses import dataclass

from ...models import GrowthProgram
from ...models_runs import AgentRoutine
from ..agent import policy
from ..agent.budget import Budget
from ..agent.policy import Policy

MONDAY = 0
WEEKLY_CONTENT_REVIEW = "weekly_content_review"


@dataclass(frozen=True)
class RoutineSpec:
    key: str
    title: str
    goal: str
    policy: Policy
    budget: Budget
    default_weekday: int
    needs_open_plan: bool = True


CATALOGUE: dict[str, RoutineSpec] = {
    WEEKLY_CONTENT_REVIEW: RoutineSpec(
        key=WEEKLY_CONTENT_REVIEW,
        title="Weekly content review",
        goal=(
            "Review this brand's latest evidence and fill real gaps in this month's plan.\n"
            "1. Call get_plan first, so you know what is already planned and what is done.\n"
            "2. Gather evidence: get_positioning (prompts lost to competitors, missing topics, cited sites), "
            "get_prompt_presence, get_keywords and get_competitor_tracking.\n"
            "3. For each strong gap that the plan does not already cover, add one task with "
            "add_calendar_task. Tie each to the exact evidence in its rationale (the prompt, keyword, "
            "competitor or site). Prefer answer pages and comparison pages for lost prompts and missing "
            "topics, and outreach for sites AI engines cite instead of the brand.\n"
            "4. Spread new tasks over the remaining weekdays of the plan. Add at most five; adding none is "
            "right when the plan already covers the evidence.\n"
            "5. Call finish with two or three sentences for the owner: what you looked at, what you added "
            "and why."
        ),
        policy=policy.ROUTINE,
        budget=Budget(max_steps=16, max_cost_usd=0.50, max_seconds=600),
        default_weekday=MONDAY,
    ),
}


def spec_for(key: str) -> RoutineSpec | None:
    return CATALOGUE.get(key)


def ensure_routines(program: GrowthProgram) -> list[AgentRoutine]:
    """Every catalogue routine has a row for this brand (on by default). Idempotent."""
    rows = []
    for spec in CATALOGUE.values():
        row, _ = AgentRoutine.objects.get_or_create(
            program=program, key=spec.key, defaults={"weekday": spec.default_weekday}
        )
        rows.append(row)
    return rows
