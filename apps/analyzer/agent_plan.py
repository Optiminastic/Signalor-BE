"""Build the Growth Agent's daily plan: today's ranked slice of a run's tasks.

The Growth Agent is a read model over ``UserAction`` — the same rows the Tasks
page shows, projected down to "what to do today". Ordering comes from the daily
re-check job (``daily_priority_rank`` / ``is_top_fix``); when that hasn't run yet
the fields are 0/False, so we fall back to raw priority rather than returning an
empty plan.

No ORM models are returned from the view — everything here is plain dicts.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta

from django.core.cache import cache
from django.db.models import Q
from django.utils import timezone

from .action_sync import PILLAR_GROUP, PILLAR_KIND, display_pillar, materialize_run_actions
from .models import ScheduledAnalysis, UserAction

DAILY_PLAN_SIZE = 5

# Manual "Refresh plan" is allowed once per this window. The plan is a *daily*
# artifact, and refresh re-runs the (LLM-free but not free) reprioritize pass, so
# one manual refresh a day is plenty. The nightly cron re-ranks regardless.
REFRESH_INTERVAL = timedelta(hours=24)


def _refresh_key(run) -> str:
    return f"agent_refresh:{run.id}"


def refresh_available_at(run) -> datetime | None:
    """When the plan may next be manually refreshed, or None if it's allowed now.

    Backed by a self-expiring cache entry keyed per run — a soft limit (a cache
    flush resets it), which is the right strength for a convenience action.
    """
    last = cache.get(_refresh_key(run))
    if not last:
        return None
    nxt = last + REFRESH_INTERVAL
    return nxt if nxt > timezone.now() else None


def mark_refreshed(run) -> None:
    cache.set(_refresh_key(run), timezone.now(), int(REFRESH_INTERVAL.total_seconds()))


_PRIORITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}
_OPEN_STATUSES = (UserAction.ActionStatus.PENDING, UserAction.ActionStatus.IN_PROGRESS)
_DONE_STATUSES = (UserAction.ActionStatus.COMPLETED, UserAction.ActionStatus.VERIFIED)

# Site audit findings about the page heading, e.g. sa:h1_missing, sa:h1_multiple.
H1_FINDING_PREFIX = "sa:h1_"


def _sort_key(action: UserAction):
    """Top fix first, then ranked (1,2,3…), then unranked by priority.

    Unranked rows (rank 0, before the nightly job runs) sort after ranked ones and
    are ordered by the recommendation's own priority so the plan is still sensible.
    """
    rec = action.recommendation
    rank = rec.daily_priority_rank if rec else 0
    is_top = rec.is_top_fix if rec else False
    priority = _PRIORITY_ORDER.get(rec.priority, 4) if rec else 4
    # rank 0 => push to the back (after all genuinely-ranked rows)
    rank_sort = rank if rank > 0 else 10_000
    return (0 if is_top else 1, rank_sort, priority)


def _action_dict(
    action: UserAction, sow_ids: frozenset[int] = frozenset(), ready_ids: frozenset[int] = frozenset()
) -> dict:
    rec = action.recommendation
    pillar = rec.pillar if rec else ""
    shown = display_pillar(pillar, rec.finding_code if rec else "")
    return {
        "action_id": action.id,
        "recommendation_id": rec.id if rec else None,
        "title": action.title,
        # The rule behind it, so the page can show its plain name.
        "finding_code": rec.finding_code if rec else "",
        "description": action.description,
        "pillar": pillar,
        "group": PILLAR_GROUP.get(shown, "On-site"),
        "priority": rec.priority if rec else "medium",
        "rank": rec.daily_priority_rank if rec else 0,
        "is_top_fix": rec.is_top_fix if rec else False,
        # Real measured GEO-score lift once the task is verified (else null). No
        # fabricated estimate; ranking is by priority + weakest pillar.
        "measured_lift": action.score_improvement,
        "effort": {
            "difficulty": rec.difficulty if rec else "",
            "minutes": rec.estimated_minutes if rec else 0,
        },
        "status": action.status,
        "kind": PILLAR_KIND.get(shown, "open"),
        # Part of a deliverable on the brand's Plan (its contracted scope of work).
        "in_sow": action.id in sow_ids,
        # The first page the finding was seen on, so "Open Page Enhancer" can open it.
        "page_url": _first_page(rec),
        # A saved Page Enhancer rewrite already fixes this action: "Review rewrite", not a new scan.
        "rewrite_ready": action.id in ready_ids,
    }


def _first_page(rec) -> str:
    pages = rec.affected_pages if rec and isinstance(rec.affected_pages, list) else []
    for page in pages:
        url = page.get("url") if isinstance(page, dict) else page
        if isinstance(url, str) and url.startswith(("http://", "https://")):
            return url[:500]
    return ""


def sow_action_ids(run) -> frozenset[int]:
    """Ids of the run's actions linked to a live Plan deliverable."""
    from .models import PlanDeliverableAction

    return frozenset(
        PlanDeliverableAction.objects.filter(
            user_action__analysis_run=run, deliverable__deleted_at__isnull=True
        ).values_list("user_action_id", flat=True)
    )


def _ai_visibility(run) -> float | None:
    """The brand's AI visibility (the Overview KPI; the GEO score is retired)."""
    from .services.overview_kpis import brand_visibility

    return brand_visibility(run)


def _brief(run) -> dict:
    org = run.organization
    next_at = None
    if org:
        sched = (
            ScheduledAnalysis.objects.filter(organization=org, is_active=True).order_by("next_run_at").first()
        )
        next_at = sched.next_run_at if sched else None
    return {
        "website": (org.url if org else "") or run.url,
        "brand_name": run.brand_name or (org.name if org else ""),
        "ai_visibility": _ai_visibility(run),
        "last_analyzed_at": run.created_at,
        "next_analysis_at": next_at,
    }


def first_wins(run) -> dict:
    """What the brand has finished so far that First 3 Wins cannot see for itself.

    ``h1_or_schema_fixed``: one H1 or schema action is done (completed or verified).
    """
    fixed = UserAction.objects.filter(analysis_run=run, status__in=_DONE_STATUSES).filter(
        Q(recommendation__pillar="schema") | Q(recommendation__finding_code__startswith=H1_FINDING_PREFIX)
    )
    return {"h1_or_schema_fixed": fixed.exists()}


def rewrite_ready_ids(run) -> frozenset[int]:
    """Actions that a saved Page Enhancer scan of this brand has a rewrite for."""
    from .models import ContentPageAudit

    ids: set[int] = set()
    for result in ContentPageAudit.objects.filter(organization_id=run.organization_id).values_list(
        "result", flat=True
    ):
        for section in (result or {}).get("sections") or []:
            ids.update(i for i in section.get("fixes") or [] if isinstance(i, int))
    return frozenset(ids)


def actions_ready(run) -> bool:
    """True once the run's Actions exist (old runs and old mode: always)."""
    from .models import PipelineJob

    if run.actions_ready_at is not None:
        return True
    # Runs from before jobs mode never had an Actions job: they are ready.
    return not PipelineJob.objects.filter(analysis_run=run, kind="actions").exists()


def ranked_open_actions(run) -> list[UserAction]:
    """The run's open tasks in the order the Actions page shows them. Reads only."""
    actions = list(
        UserAction.objects.filter(analysis_run=run, status__in=_OPEN_STATUSES).select_related(
            "recommendation"
        )
    )
    actions.sort(key=_sort_key)
    return actions


def done_action_count(run) -> int:
    return UserAction.objects.filter(analysis_run=run, status__in=_DONE_STATUSES).count()


def build_agent_plan(run, owner_email: str, *, today: date) -> dict:
    """Assemble the full plan payload for ``run``.

    Materializes the run's recommendations into tasks on first view so the page is
    never empty when the run has recommendations (idempotent — a no-op afterwards).
    """
    if not UserAction.objects.filter(analysis_run=run).exists():
        materialize_run_actions(run, owner_email)

    open_actions = ranked_open_actions(run)
    done_count = done_action_count(run)

    # Show the full ranked backlog grouped by display bucket (not just the top N):
    # the Growth Agent is the brand's whole task list for the run, ranked, with the
    # top ``DAILY_PLAN_SIZE`` called out as today's focus.
    sow_ids = sow_action_ids(run)
    ready_ids = rewrite_ready_ids(run)
    groups: dict[str, list] = {}
    for action in open_actions:
        d = _action_dict(action, sow_ids, ready_ids)
        groups.setdefault(d["group"], []).append(d)

    # Group display order: Content, On-site, Off-page.
    order = {"Content": 0, "On-site": 1, "Off-page": 2}
    ordered_groups = sorted(groups.items(), key=lambda kv: order.get(kv[0], 9))

    top_fix = next(
        (
            _action_dict(a, sow_ids, ready_ids)
            for a in open_actions
            if a.recommendation and a.recommendation.is_top_fix
        ),
        None,
    )

    next_refresh = refresh_available_at(run)
    return {
        "generated_for": today.isoformat(),
        "run_slug": run.slug,
        "brief": _brief(run),
        "top_fix": top_fix,
        "groups": [{"pillar": name, "actions": items} for name, items in ordered_groups],
        "wins": first_wins(run),
        "counts": {
            "today": min(DAILY_PLAN_SIZE, len(open_actions)),
            "backlog": len(open_actions),
            "done": done_count,
        },
        # Null ⇒ refresh allowed now; otherwise the ISO time it next becomes allowed.
        "refresh_available_at": next_refresh.isoformat() if next_refresh else None,
        # False while the analysis's Actions are still being built (jobs mode: the run
        # completes at its score and Actions follow); the page shows "preparing".
        "actions_ready": actions_ready(run),
    }
