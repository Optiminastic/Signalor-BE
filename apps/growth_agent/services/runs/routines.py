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
FRIDAY = 4
WEEKLY_CONTENT_REVIEW = "weekly_content_review"
WEEKLY_DASHBOARD_BRIEF = "weekly_dashboard_brief"


@dataclass(frozen=True)
class RoutineSpec:
    key: str
    title: str
    goal: str
    policy: Policy
    budget: Budget
    default_weekday: int
    needs_open_plan: bool = True
    # False for a routine the owner has to switch on: it is created for the brand, but off.
    default_enabled: bool = True


CATALOGUE: dict[str, RoutineSpec] = {
    WEEKLY_CONTENT_REVIEW: RoutineSpec(
        key=WEEKLY_CONTENT_REVIEW,
        title="Weekly content review",
        goal=(
            "Review this brand's latest evidence and fill real gaps in this month's plan.\n"
            "1. Call get_plan first, so you know what is already planned and what is done.\n"
            "2. Gather evidence: get_positioning (prompts lost to competitors, missing topics, cited sites), "
            "get_prompt_presence, get_keywords and get_competitor_tracking. Then read_dashboard area "
            "prompts for the weakest tracked prompts (which engines leave the brand out, which sites they "
            "cite instead) and area content for the articles and topics that already exist, so you do "
            "not plan a page the brand already has.\n"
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
    WEEKLY_DASHBOARD_BRIEF: RoutineSpec(
        key=WEEKLY_DASHBOARD_BRIEF,
        title="Weekly dashboard brief",
        goal=(
            "Write the owner a short brief on where the brand stands this week. Change nothing.\n"
            "1. Start from the dashboard snapshot you were given.\n"
            "2. Call read_dashboard for the areas that explain it: visibility (the figures and their "
            "change), prompts (the weakest prompts and who is cited instead), competitors, tasks and "
            "recommendations (what is open), site_audit and analytics. Skip an area that has no data.\n"
            "3. Call finish with the brief, in plain words: one sentence on the overall direction with "
            "the key figure and its change; the two or three things that moved most; then the three "
            "most useful things for the owner to do next, each tied to a figure you read and to the "
            "dashboard page where they can act on it. State only figures a tool or the snapshot gave you."
        ),
        policy=policy.BRIEF,
        budget=Budget(max_steps=12, max_cost_usd=0.40, max_seconds=600),
        default_weekday=FRIDAY,
        needs_open_plan=False,
        default_enabled=False,
    ),
}


def spec_for(key: str) -> RoutineSpec | None:
    return CATALOGUE.get(key)


def ensure_routines(program: GrowthProgram) -> list[AgentRoutine]:
    """Every catalogue routine has a row for this brand, on or off as its spec says. Idempotent."""
    rows = []
    for spec in CATALOGUE.values():
        row, _ = AgentRoutine.objects.get_or_create(
            program=program,
            key=spec.key,
            defaults={"weekday": spec.default_weekday, "enabled": spec.default_enabled},
        )
        rows.append(row)
    return rows
