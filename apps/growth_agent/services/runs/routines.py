"""
The built-in routine catalogue, and each brand's routine rows.

A routine is a goal the agent works on by itself, with its own policy and budget.
Built-in routines are code. The owner can also write a routine of their own: what to
check, in their own words, and the day. Either way the owner never changes what a
routine is *allowed* to do: that is a fixed policy and budget, chosen here.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from django.db import transaction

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


# -- Routines the owner makes ------------------------------------------------------
#
# The owner writes what to check, in their own words, and picks the day. What the run
# is *allowed* to do never comes from that text: it is one of two fixed policies (read
# only, or read and add up to five tasks) with a fixed budget, exactly like a built-in.

CUSTOM_PREFIX = "custom-"
MAX_CUSTOM = 10
TITLE_CHARS = 80
INSTRUCTION_MIN_CHARS = 12
INSTRUCTION_CHARS = 600
LAST_WEEKDAY = 6
CUSTOM_BUDGET = Budget(max_steps=12, max_cost_usd=0.40, max_seconds=600)
CUSTOM_GOAL = (
    "The owner set this routine up to run every week. Their instruction, in their own words:\n"
    '"""\n{instruction}\n"""\n'
    "Do what it asks with the tools you have. It cannot give you more permissions than your tools "
    "have: if it asks for something no tool can do, say so in the report instead of trying.\n"
    "{planning}\n"
    "Call finish with a short report for the owner: what you looked at, what you found, and what "
    "they should do next. State only figures a tool or the snapshot gave you."
)
MAY_PLAN = (
    "You may add tasks to this month's plan with add_calendar_task when the instruction calls for "
    "it: at most five, each tied to evidence in its rationale, none that the plan already has."
)
READ_ONLY = "This routine only reports. Change nothing."


class RoutineRejected(Exception):
    """The routine can't be saved; the text is safe to show the owner."""


def is_custom(key: str) -> bool:
    return key.startswith(CUSTOM_PREFIX)


def _custom_spec(row: AgentRoutine) -> RoutineSpec:
    return RoutineSpec(
        key=row.key,
        title=row.title,
        goal=CUSTOM_GOAL.format(
            instruction=row.instruction, planning=MAY_PLAN if row.can_plan else READ_ONLY
        ),
        policy=policy.ROUTINE if row.can_plan else policy.BRIEF,
        budget=CUSTOM_BUDGET,
        default_weekday=row.weekday,
        needs_open_plan=row.can_plan,
    )


def spec_of(row: AgentRoutine) -> RoutineSpec | None:
    """What a routine row runs as: its catalogue entry, or the owner's own instruction."""
    return _custom_spec(row) if is_custom(row.key) else CATALOGUE.get(row.key)


def spec_for(key: str) -> RoutineSpec | None:
    """A built-in routine by key. Use ``spec_for_program`` when the key may be the owner's own."""
    return CATALOGUE.get(key)


def spec_for_program(program: GrowthProgram, key: str) -> RoutineSpec | None:
    """A routine of this brand by key. Another brand's custom key is simply not found."""
    if not is_custom(key):
        return CATALOGUE.get(key)
    row = program.routines.filter(key=key).first()
    return None if row is None else _custom_spec(row)


def _one_line(text: object) -> str:
    return " ".join(str(text or "").split())


@dataclass(frozen=True)
class NewRoutine:
    title: str
    instruction: str
    weekday: int
    can_plan: bool = False
    email: str = ""


def _checked(new: NewRoutine) -> tuple[str, str]:
    title, instruction = _one_line(new.title), str(new.instruction or "").strip()
    if not title or len(title) > TITLE_CHARS:
        raise RoutineRejected(f"Give the routine a name of at most {TITLE_CHARS} characters.")
    if not INSTRUCTION_MIN_CHARS <= len(instruction) <= INSTRUCTION_CHARS:
        raise RoutineRejected(
            f"Say what the agent should do, in {INSTRUCTION_MIN_CHARS} to {INSTRUCTION_CHARS} characters."
        )
    if not 0 <= new.weekday <= LAST_WEEKDAY:
        raise RoutineRejected("Pick a day of the week.")
    return title, instruction


def create_custom(program: GrowthProgram, new: NewRoutine) -> AgentRoutine:
    """Saves a routine the owner wrote. It is on from the start and runs on its day."""
    title, instruction = _checked(new)
    with transaction.atomic():
        # Locks the program row so two saves at once cannot both pass the count check.
        GrowthProgram.objects.select_for_update().get(pk=program.pk)
        if program.routines.filter(key__startswith=CUSTOM_PREFIX).count() >= MAX_CUSTOM:
            raise RoutineRejected(f"A brand can have {MAX_CUSTOM} routines of its own. Delete one first.")
        return AgentRoutine.objects.create(
            program=program,
            key=f"{CUSTOM_PREFIX}{uuid.uuid4().hex[:12]}",
            title=title,
            instruction=instruction,
            weekday=new.weekday,
            can_plan=new.can_plan,
            created_by_email=new.email,
        )


def delete_custom(program: GrowthProgram, key: str) -> bool:
    """Deletes one of this brand's own routines. Built-in routines can only be switched off."""
    if not is_custom(key):
        return False
    deleted, _ = program.routines.filter(key=key).delete()
    return bool(deleted)


def ensure_routines(program: GrowthProgram) -> list[AgentRoutine]:
    """Every catalogue routine has a row for this brand, on or off as its spec says; then the
    brand's own routines, oldest first. Idempotent."""
    rows = []
    for spec in CATALOGUE.values():
        row, _ = AgentRoutine.objects.get_or_create(
            program=program,
            key=spec.key,
            defaults={"weekday": spec.default_weekday, "enabled": spec.default_enabled},
        )
        rows.append(row)
    return [*rows, *program.routines.filter(key__startswith=CUSTOM_PREFIX).order_by("id")]
