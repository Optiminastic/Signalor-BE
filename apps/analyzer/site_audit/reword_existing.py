"""Put the plain wording on recommendations and open Actions saved before it existed.

An analysis only keeps its summary, not each tool's raw findings, so existing rows are
reworded in place from what they stored: a catalogue kind gets the catalogue's wording,
a tool finding is matched onto the catalogue (tool_kinds) or reworded by AI once
(wording.py), and an informational finding is removed. Only untouched (pending) Actions
are ever deleted; started and finished ones keep their history and just take the new title.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass

from django.db import transaction

from apps.analyzer.models import Recommendation, UserAction

from . import rules, tool_kinds, wording
from .mapping import DESCRIPTION_MAX, FINDING_PREFIX, TITLE_MAX
from .rule import TECHNICAL_DETAIL, Rule

OPEN = (UserAction.ActionStatus.PENDING, UserAction.ActionStatus.IN_PROGRESS)


@dataclass
class Totals:
    reworded: int = 0
    merged: int = 0
    removed: int = 0
    unchanged: int = 0
    actions_deleted: int = 0


def _with_detail(description: str, tool_text: str) -> str:
    detail = f"{TECHNICAL_DETAIL}{tool_text}"
    if detail in description:
        return description
    body = detail if description.strip() == tool_text.strip() else f"{description}\n{detail}"
    return body[:DESCRIPTION_MAX]


def _rule_fields(rule: Rule) -> dict:
    return {
        "title": rule.label[:TITLE_MAX],
        "why": rule.why,
        "action": rule.guide(),
        "pillar": rule.pillar,
        "category": rule.pillar,
        "priority": rule.priority,
        "difficulty": rule.difficulty,
        "estimated_minutes": rule.minutes,
        "xp_reward": rule.xp,
    }


def _plan(rec: Recommendation, saved: dict) -> tuple[str, str, dict] | None:
    """(outcome, new code, new fields) for one row; None to leave it alone."""
    name = rec.finding_code[len(FINDING_PREFIX) :]
    if not wording.needs_wording(rec.finding_code):
        rule = rules.RULES.get(name)
        return ("reworded", rec.finding_code, _rule_fields(rule)) if rule else None
    engine, key = name.split(":", 1)
    if tool_kinds.is_noise(engine, rec.title):
        return ("removed", rec.finding_code, {})
    kind = tool_kinds.kind_for(engine, key, rec.title)
    if kind:
        fields = {**_rule_fields(rules.RULES[kind]), "description": _with_detail(rec.description, rec.title)}
        return ("reworded", f"{FINDING_PREFIX}{kind}", fields)
    if rec.finding_code in saved:
        return (
            "reworded",
            rec.finding_code,
            wording.fields(saved[rec.finding_code], rec.title, rec.description),
        )
    return None


def _drop(rec: Recommendation, totals: Totals) -> None:
    """Delete the row's untouched Actions, and the row itself once nothing else points at it."""
    deleted, _ = UserAction.objects.filter(
        recommendation=rec, status=UserAction.ActionStatus.PENDING
    ).delete()
    totals.actions_deleted += deleted
    if not rec.user_actions.exists() and not rec.auto_fix_jobs.exists():
        rec.delete()


def _apply(rec: Recommendation, code: str, fields: dict) -> None:
    for name, value in {**fields, "finding_code": code}.items():
        setattr(rec, name, value)
    rec.save()
    UserAction.objects.filter(recommendation=rec, status__in=OPEN).update(
        title=rec.title[:TITLE_MAX], description=rec.description
    )


@transaction.atomic
def _reword_run(recs: list[Recommendation], saved: dict, totals: Totals, dry_run: bool) -> None:
    seen: set[str] = set()
    for rec in recs:
        plan = _plan(rec, saved)
        if plan is None:
            totals.unchanged += 1
            continue
        outcome, code, fields = plan
        if outcome == "removed":
            totals.removed += 1
            if not dry_run:
                _drop(rec, totals)
            continue
        merged = code in seen  # a second row of the same kind in this run: keep only the first
        seen.add(code)
        totals.merged += merged
        totals.reworded += not merged
        if dry_run:
            continue
        if merged:
            _drop(rec, totals)
        if rec.pk:  # still there: it has started or finished Actions, so it takes the new wording
            _apply(rec, code, fields)


def reword_existing(*, dry_run: bool = False, use_ai: bool = True) -> Totals:
    """Reword every Site Audit recommendation and its open Actions. Returns what changed."""
    recs = list(
        Recommendation.objects.filter(finding_code__startswith=FINDING_PREFIX).order_by(
            "analysis_run_id", "id"
        )
    )
    unmatched = {
        r.finding_code: r.title
        for r in recs
        if wording.needs_wording(r.finding_code) and _plan(r, {}) is None
    }
    saved = wording.wordings(unmatched) if use_ai and unmatched else {}
    totals = Totals()
    by_run: dict[int, list[Recommendation]] = defaultdict(list)
    for rec in recs:
        by_run[rec.analysis_run_id].append(rec)
    for run_recs in by_run.values():
        _reword_run(run_recs, saved, totals, dry_run)
    return totals
