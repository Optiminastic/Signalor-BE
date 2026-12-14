"""
Outreach from the chat: "where should we get offsite mentions?" turned into drafts.

The pages come from the brand's positioning report: third-party pages AI engines
cite for the brand's prompts that leave the brand out. For each, the agent reuses
the plan's task or adds one for today, and starts drafting it now on the
background queue, through the normal channel path. Drafting sends nothing: every
email waits for the owner's approval of that exact draft (Phase 1).
"""

from __future__ import annotations

from django.db import transaction
from django.utils import timezone

from ...models import GrowthCycle, GrowthProgram, GrowthTask, PositioningReport
from ..planning.plan import active_cycle, latest_complete_report
from ..planning.tactics import SOURCE_TACTICS, TACTICS
from .plan_tools import week_of
from .results import Failure, ToolResult

DEFAULT_LIMIT = 10
MAX_LIMIT = 20
# Tasks in these states are drafted already (or being drafted): shown, not started again.
IN_HAND = (
    GrowthTask.Status.READY,
    GrowthTask.Status.AWAITING_APPROVAL,
    GrowthTask.Status.EXECUTING,
    GrowthTask.Status.DONE,
)

DRAFT_OUTREACH_DESCRIPTION = (
    "Find third-party pages AI engines cite for the brand's prompts that don't mention the brand "
    "(lists, publishers, video), and start drafting a personalised outreach email for each, from the "
    "brand's Gmail. Use for 'where should we get mentions', 'get us onto these lists', 'do outreach'. "
    "Drafts are written in the background and appear as cards; nothing is sent until the owner approves "
    "each draft. Optionally pass domains to draft only for those sites."
)
DRAFT_OUTREACH_PARAMETERS = {
    "type": "object",
    "properties": {
        "domains": {"type": "array", "items": {"type": "string"}, "description": "Only these sites."},
        "limit": {"type": "integer", "minimum": 1, "maximum": MAX_LIMIT, "description": "How many drafts."},
    },
}


def _limit(args: dict) -> int:
    value = args.get("limit", DEFAULT_LIMIT)
    return max(1, min(MAX_LIMIT, value)) if isinstance(value, int) else DEFAULT_LIMIT


def _wanted(report: PositioningReport, args: dict) -> list[dict]:
    """Cited gaps a channel can pitch, in the report's ranking, optionally only the named domains."""
    names = {d.strip().lower() for d in args.get("domains") or [] if isinstance(d, str) and d.strip()}
    gaps = [g for g in report.citation_gaps if g.get("source_type") in SOURCE_TACTICS and g.get("domain")]
    return [g for g in gaps if not names or g["domain"].lower() in names]


def _task_for(cycle: GrowthCycle, gap: dict) -> tuple[GrowthTask, bool]:
    """The plan's task for this page, or a new one for today. Returns (task, needs_drafting)."""
    tactic = TACTICS[SOURCE_TACTICS[gap["source_type"]]]
    domain = gap["domain"]
    existing = (
        cycle.tasks.filter(tactic=tactic.key, target__iexact=domain)
        .exclude(status__in=(GrowthTask.Status.SKIPPED, GrowthTask.Status.FAILED))
        .first()
    )
    if existing is not None:
        return existing, existing.status == GrowthTask.Status.PLANNED
    examples = gap.get("example_urls") or []
    today = max(timezone.now().date(), cycle.starts_on)
    task = GrowthTask.objects.create(
        cycle=cycle,
        week=week_of(cycle, today),
        scheduled_for=today,
        channel=tactic.channel,
        tactic=tactic.key,
        title=tactic.title.format(target=domain, prompts=gap.get("prompts", ""), engines="AI engines"),
        rationale=f"AI engines cite {domain} for {gap.get('prompts', 'several')} of the brand's prompts.",
        target=domain,
        target_url=examples[0] if examples else f"https://{domain}",
        effort=tactic.effort,
    )
    return task, True


def _dispatch(task_ids: list[int]) -> None:
    from ...analysis_tasks import dispatch_prepare  # noqa: PLC0415  (avoids an import cycle)

    for task_id in task_ids:
        dispatch_prepare(task_id)


def draft_outreach(program: GrowthProgram, args: dict) -> ToolResult:
    cycle = active_cycle(program)
    report = latest_complete_report(program)
    if cycle is None or report is None:
        return ToolResult.fail(Failure.UNAVAILABLE, "There is no open month plan or positioning report yet.")
    gaps = _wanted(report, args)
    if not gaps:
        return ToolResult.fail(
            Failure.NOT_FOUND, "No cited pages to pitch were found.", "Try without domains."
        )
    picked = gaps[: _limit(args)]
    with transaction.atomic():
        pairs = [_task_for(cycle, gap) for gap in picked]
    to_draft = [task.id for task, needs in pairs if needs]
    _dispatch(to_draft)  # after the block: the tasks are committed before a worker looks for them
    data = {
        "cited_pages_found": len(gaps),
        "drafting": len(to_draft),
        "already_drafted": len(pairs) - len(to_draft),
        "sites": [task.target for task, _ in pairs],
        "note": "Drafts appear as cards under this reply. Nothing is sent until the owner approves each one.",
    }
    return ToolResult.success(data, changed=[task.id for task, _ in pairs])


def stat(data: dict) -> str:
    found = data.get("cited_pages_found")
    return f"found {found} cited pages" if isinstance(found, int) and found > 0 else ""
