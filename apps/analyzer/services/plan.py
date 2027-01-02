"""The Plan tab, built from the brand's real Actions (.planning/specs/plan-tab.md, v1).

Deterministic rules, no AI:
- one deliverable per Action (matched by title, so re-analyses never duplicate);
- pillar from the Action's recommendation (or its action type);
- status from the Action: not started -> ready to share; started or done ->
  awaiting client; verified on the live site -> live (tracking); AI visibility
  measured IMPACT_DELAY_DAYS later -> impact verified, with the real change.
Share stamps the shared date; Verify re-checks the linked Actions on the live site.
"""

from __future__ import annotations

from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from ..action_sync import display_pillar
from ..models import AnalysisRun, PlanDeliverable, PlanDeliverableAction, UserAction
from .overview_kpis import brand_visibility
from .sow_seed import has_sow_plan, seed_if_new

P, Own, St = PlanDeliverable.Pillar, PlanDeliverable.Owner, PlanDeliverable.Status
IMPACT_DELAY_DAYS = 14  # AI pickup: impact is measured on an analysis at least this long after going live

RECOMMENDATION_PILLAR = {
    "schema": P.SCHEMA,
    "technical": P.TECHNICAL,
    "content": P.CONTENT,
    "eeat": P.CONTENT,
}
ACTION_TYPE_PILLAR = {
    "add_schema": P.SCHEMA, "add_faq_schema": P.SCHEMA, "add_article_schema": P.SCHEMA,
    "add_robots": P.TECHNICAL, "add_sitemap": P.TECHNICAL, "add_llms_txt": P.TECHNICAL, "enable_https": P.TECHNICAL,
    "add_about": P.CONTENT, "add_author": P.CONTENT, "add_faq": P.CONTENT, "add_structure": P.CONTENT,
    "improve_readability": P.CONTENT, "add_citations": P.CONTENT,
}  # fmt: skip
PILLAR_OWNER = {
    P.TECHNICAL: Own.CLIENT_DEV,
    P.SCHEMA: Own.CLIENT_DEV,
    P.CONTENT: Own.CLIENT_CONTENT,
    P.OFF_PAGE: Own.AGENCY,
}
RESPONSIBILITY = {
    P.TECHNICAL: ("Diagnose the issue and write the exact fix", "Deploy the fix to the live site"),
    P.SCHEMA: ("Write the structured data (JSON-LD)", "Add it to the site's pages"),
    P.CONTENT: ("Brief and draft the content", "Review, approve and publish it"),
    P.OFF_PAGE: ("Find the placements and do the outreach", "Approve what goes out under the brand"),
}


def pillar_for(action: UserAction) -> str:
    rec = action.recommendation
    if rec is not None:
        shown = display_pillar((rec.pillar or "").lower(), rec.finding_code or "")
        if shown in RECOMMENDATION_PILLAR:
            return RECOMMENDATION_PILLAR[shown]
    return ACTION_TYPE_PILLAR.get(action.action_type, P.OFF_PAGE)


def _seed_fields(action: UserAction) -> dict:
    """A new deliverable's status and dates, from where its Action stands now."""
    started = action.started_at or action.created_at
    if action.verified_at or action.status == UserAction.ActionStatus.VERIFIED:
        return {
            "status": St.LIVE_TRACKING,
            "shared_at": started,
            "live_at": action.verified_at or action.updated_at,
        }
    if action.status in (
        UserAction.ActionStatus.IN_PROGRESS,
        UserAction.ActionStatus.AWAITING_CLIENT,
        UserAction.ActionStatus.COMPLETED,
    ):
        return {"status": St.AWAITING_CLIENT, "shared_at": started}
    return {"status": St.READY_TO_SHARE}


def _org_actions(run: AnalysisRun):
    return UserAction.objects.filter(analysis_run__organization_id=run.organization_id).select_related(
        "recommendation"
    )


@transaction.atomic
def sync_from_actions(run: AnalysisRun) -> int:
    """Create a deliverable for every Action not yet in the plan. Returns how many were added.

    A plan started from the Master SOW is the SOW's 30 activities, so findings do not
    add rows of their own to it (they are not turned into deliverables here).
    """
    if run.organization_id and has_sow_plan(run.organization_id):
        return 0
    linked = set(
        PlanDeliverableAction.objects.filter(deliverable__organization_id=run.organization_id).values_list(
            "user_action_id", flat=True
        )
    )
    by_title = {
        d.title.strip().lower(): d
        for d in PlanDeliverable.objects.filter(organization_id=run.organization_id, deleted_at__isnull=True)
    }
    added = 0
    for action in _org_actions(run).exclude(pk__in=linked).order_by("created_at"):
        key = action.title.strip().lower()
        deliverable = by_title.get(key)
        if deliverable is None:
            pillar = pillar_for(action)
            agency, client = RESPONSIBILITY[pillar]
            deliverable = PlanDeliverable.objects.create(
                organization_id=run.organization_id,
                title=action.title[:255],
                pillar=pillar,
                owner=PILLAR_OWNER[pillar],
                agency_responsibility=agency,
                client_responsibility=client,
                created_by_email=action.user_email,
                **_seed_fields(action),
            )
            by_title[key] = deliverable
            added += 1
        PlanDeliverableAction.objects.get_or_create(deliverable=deliverable, user_action=action)
    return added


def _visibility_around(run: AnalysisRun, live_at) -> tuple[float | None, float | None]:
    """AI visibility on the last analysis before going live and the first one IMPACT_DELAY_DAYS after."""
    runs = AnalysisRun.objects.filter(organization_id=run.organization_id, status=AnalysisRun.Status.COMPLETE)
    before = runs.filter(created_at__lt=live_at).order_by("-created_at").first()
    after = (
        runs.filter(created_at__gte=live_at + timedelta(days=IMPACT_DELAY_DAYS))
        .order_by("created_at")
        .first()
    )
    if before is None or after is None:
        return None, None
    return brand_visibility(before), brand_visibility(after)


def refresh_impact(run: AnalysisRun) -> None:
    """Measure impact for live deliverables whose impact analysis now exists."""
    pending = PlanDeliverable.objects.filter(
        organization_id=run.organization_id,
        deleted_at__isnull=True,
        status=St.LIVE_TRACKING,
        live_at__isnull=False,
    )
    for d in pending:
        before, after = _visibility_around(run, d.live_at)
        if before is not None and after is not None:
            d.impact_points = round(after - before, 1)
            d.impact_measured_at = timezone.now()
            d.status = St.IMPACT_VERIFIED
            d.save(update_fields=["impact_points", "impact_measured_at", "status", "updated_at"])


def _action_progress(d: PlanDeliverable) -> dict:
    actions = [link.user_action for link in d.action_links.all()]
    done = sum(1 for a in actions if a.verified_at or a.status in ("completed", "verified"))
    return {"done": done, "total": len(actions)}


def serialize(d: PlanDeliverable) -> dict:
    return {
        "id": d.pk,
        "title": d.title,
        "pillar": d.pillar,
        "owner": d.owner,
        "status": d.status,
        "shared_at": d.shared_at.isoformat() if d.shared_at else None,
        "live_at": d.live_at.isoformat() if d.live_at else None,
        "impact_points": d.impact_points,
        "live_check_message": d.live_check_message,
        "actions": _action_progress(d),
        "agency_responsibility": d.agency_responsibility,
        "client_responsibility": d.client_responsibility,
    }


def plan_payload(run: AnalysisRun, limit: int = 200) -> dict:
    """The Plan for the run's brand: sync from Actions, measure impact, list."""
    from ..action_sync import materialize_run_actions
    from ..agent_plan import actions_ready

    ready = actions_ready(run)
    if ready and run.organization_id:
        # Build the run's Actions if nobody opened the Actions page yet (idempotent).
        materialize_run_actions(run, run.organization.owner_email)
    seed_if_new(run)
    sync_from_actions(run)
    refresh_impact(run)
    rows = (
        PlanDeliverable.objects.filter(organization_id=run.organization_id, deleted_at__isnull=True)
        .prefetch_related("action_links__user_action")
        .order_by("created_at")[:limit]
    )
    deliverables = [serialize(d) for d in rows]
    return {
        "actions_ready": ready,
        "awaiting_client": sum(1 for d in deliverables if d["status"] == St.AWAITING_CLIENT),
        "deliverables": deliverables,
    }


@transaction.atomic
def create_deliverables(run: AnalysisRun, items: list[dict], email: str = "") -> dict:
    """Add deliverables the agency planned by hand (Add, Import, Master SOW "Add to
    Forecast"). Not tied to an Action, so analyses never change or remove them.

    A shared date makes it wait on the client; otherwise it is ready to share. A title
    already in the brand's plan (any case) is skipped, so a repeated add or import never
    duplicates. Returns the created rows and the skipped titles.
    """
    taken = {
        t.strip().lower()
        for t in PlanDeliverable.objects.filter(
            organization_id=run.organization_id, deleted_at__isnull=True
        ).values_list("title", flat=True)
    }
    created, skipped = [], []
    for item in items:
        title = item["title"].strip()
        key = title.lower()
        if key in taken:
            skipped.append(title)
            continue
        taken.add(key)
        agency, client = RESPONSIBILITY[item["pillar"]]
        shared_at = item.get("shared_at")
        created.append(
            PlanDeliverable.objects.create(
                organization_id=run.organization_id,
                title=title,
                pillar=item["pillar"],
                owner=item["owner"],
                status=St.AWAITING_CLIENT if shared_at else St.READY_TO_SHARE,
                shared_at=shared_at,
                agency_responsibility=agency,
                client_responsibility=client,
                created_by_email=email,
            )
        )
    return {"created": [serialize(d) for d in created], "skipped": skipped}


def share(deliverable: PlanDeliverable) -> PlanDeliverable:
    """Mark shared with the client. Idempotent: the first shared date is kept."""
    if deliverable.shared_at is None:
        deliverable.shared_at = timezone.now()
    if deliverable.status == St.READY_TO_SHARE:
        deliverable.status = St.AWAITING_CLIENT
    deliverable.save(update_fields=["shared_at", "status", "updated_at"])
    return deliverable


def verify(deliverable: PlanDeliverable) -> dict:
    """Re-check the linked Actions on the live site; live when all of them pass.
    Idempotent: a live deliverable keeps its live date."""
    from ..task_verify import verify_action

    if deliverable.live_at is not None:
        return {"verified": True, "live_at": deliverable.live_at.isoformat(), "message": "Already live"}
    actions = [link.user_action for link in deliverable.action_links.select_related("user_action")]
    messages = []
    for action in actions:
        if action.verified_at is None:
            result = verify_action(action)
            messages.append(result.get("message", ""))
            action.refresh_from_db()
    all_live = bool(actions) and all(a.verified_at for a in actions)
    now = timezone.now()
    deliverable.live_checked_at = now
    deliverable.live_check_message = (
        "Verified live on the site"
        if all_live
        else ("; ".join(m for m in messages if m)[:1000] or "Not live yet")
    )
    fields = ["live_checked_at", "live_check_message", "updated_at"]
    if all_live:
        deliverable.live_at = now
        deliverable.status = St.LIVE_TRACKING
        deliverable.shared_at = deliverable.shared_at or now
        fields += ["live_at", "status", "shared_at"]
    deliverable.save(update_fields=fields)
    return {
        "verified": all_live,
        "live_at": deliverable.live_at.isoformat() if deliverable.live_at else None,
        "message": deliverable.live_check_message,
    }
