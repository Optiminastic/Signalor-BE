"""The top-bar notification feed, built from activity the platform already records.

No notification table: each item is derived from existing rows, so nothing has to be
written when an event happens and nothing can drift. Items:

- an analysis of one of the caller's brands finished or failed;
- a task someone else assigned to the caller.

Scoped to the brands the caller may read (``accessible_org_ids``) and to tasks assigned
to them. "Read" state lives in the browser (the time the bell was last opened).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from django.utils import timezone

from ..access import accessible_org_ids
from ..models import AnalysisRun, UserAction

WINDOW = timedelta(days=30)
LIMIT = 20


def _brand(run: AnalysisRun) -> str:
    return run.brand_name or (run.organization.name if run.organization else "") or run.url


def _run_item(run: AnalysisRun) -> dict:
    slug = run.organization.slug if run.organization else ""
    if run.status == AnalysisRun.Status.COMPLETE:
        return {
            "id": f"run-{run.id}-complete",
            "kind": "analysis_complete",
            "title": f"Analysis finished for {_brand(run)}",
            "detail": "Your scores, prompts and actions are up to date.",
            "at": (run.actions_ready_at or run.updated_at).isoformat(),
            "path": f"/dashboard/{slug}" if slug else "",
        }
    return {
        "id": f"run-{run.id}-failed",
        "kind": "analysis_failed",
        "title": f"Analysis didn't finish for {_brand(run)}",
        "detail": "Open the Overview to run it again.",
        "at": run.updated_at.isoformat(),
        "path": f"/dashboard/{slug}" if slug else "",
    }


def _task_item(action: UserAction) -> dict:
    run = action.analysis_run
    slug = run.organization.slug if run and run.organization else ""
    return {
        "id": f"task-{action.id}",
        "kind": "task_assigned",
        "title": "A task was assigned to you",
        "detail": action.title,
        "at": action.created_at.isoformat(),
        "path": f"/dashboard/{slug}/tasks/{action.id}" if slug else "",
    }


def feed(email: str, now: datetime | None = None) -> list[dict]:
    """The caller's newest notifications, newest first."""
    normalized = (email or "").lower().strip()
    if not normalized:
        return []
    since = (now or timezone.now()) - WINDOW
    runs = (
        AnalysisRun.objects.filter(
            organization_id__in=accessible_org_ids(normalized),
            status__in=[AnalysisRun.Status.COMPLETE, AnalysisRun.Status.FAILED],
            updated_at__gte=since,
        )
        .select_related("organization")
        .order_by("-updated_at")[:LIMIT]
    )
    tasks = (
        UserAction.objects.filter(assignee_email__iexact=normalized, created_at__gte=since)
        .exclude(user_email__iexact=normalized)
        .select_related("analysis_run__organization")
        .order_by("-created_at")[:LIMIT]
    )
    items = [_run_item(r) for r in runs] + [_task_item(a) for a in tasks]
    return sorted(items, key=lambda i: i["at"], reverse=True)[:LIMIT]
