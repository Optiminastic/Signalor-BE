"""One adapter per action source. Read-only: each maps its own app's rows into
``LedgerAction`` and changes nothing in that app.

Every adapter takes the organization and the start of the window, and returns that
organization's actions taken since then. Org scoping happens here, in the query, so
no caller can forget it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from django.db.models import Q

from apps.analyzer.models import GeoImprovement, Recommendation, UserAction
from apps.github_agent.models import GithubFixJob
from apps.growth_agent.models import GrowthTask
from apps.organizations.models import Organization
from apps.signals.models import TrackerSite

from .types import Actor, Kind, LedgerAction

Adapter = Callable[[Organization, datetime], list[LedgerAction]]

# --- Growth Agent -------------------------------------------------------------

GROWTH_KINDS: dict[str, Kind] = {
    "satellite_content": Kind.SATELLITE_ARTICLE,
    "guest_outreach": Kind.GUEST_POST,
    "owned_content": Kind.CONTENT,
    "owned_social": Kind.SOCIAL_POST,
    "entity": Kind.LISTING,
    "directories": Kind.LISTING,
}


def growth_actions(org: Organization, since: datetime) -> list[LedgerAction]:
    """Done Growth Agent tasks. Live when verified, else when last updated to done."""
    in_window = Q(verified_at__gte=since) | Q(verified_at__isnull=True, updated_at__gte=since)
    tasks = GrowthTask.objects.filter(
        in_window, cycle__program__organization=org, status=GrowthTask.Status.DONE
    ).only("id", "channel", "title", "status", "verified_at", "updated_at", "evidence_url")
    actions = []
    for t in tasks:
        live = t.verified_at or t.updated_at
        actions.append(
            LedgerAction(
                source="growth_task",
                source_id=t.id,
                kind=GROWTH_KINDS.get(t.channel, Kind.OUTREACH),
                title=t.title,
                actor=Actor.SIGNALOR,
                status=t.status,
                at=live,
                live_at=live,
                live_detail="Verified" if t.verified_at else None,
                target_url=org.url or "",
                evidence_url=t.evidence_url,
            )
        )
    return actions


# --- GitHub Agent -------------------------------------------------------------


def _fix_kind(job: GithubFixJob) -> Kind:
    if job.content_edits:
        return Kind.CONTENT
    if any("schema" in str(code).lower() for code in job.finding_codes or []):
        return Kind.SCHEMA_FIX
    return Kind.TECHNICAL_FIX


def _fix_title(job: GithubFixJob, titles: dict[int, str]) -> str:
    if job.recommendation_id and job.recommendation_id in titles:
        return titles[job.recommendation_id]
    codes = ", ".join(str(c) for c in job.finding_codes or [])
    return f"Fix: {codes}" if codes else "Code fix"


def github_actions(org: Organization, since: datetime) -> list[LedgerAction]:
    """Fix PRs that were opened (proposed, not live) or merged (live)."""
    jobs = [
        j
        for j in GithubFixJob.objects.filter(
            installation__organization=org,
            status__in=[GithubFixJob.Status.OPEN, GithubFixJob.Status.MERGED],
            created_at__gte=since,
        )
        # The tracker install PR is shown as the tracker action instead (tracker_actions).
        if TRACKING_FIX not in (j.finding_codes or [])
    ]
    rec_ids = {j.recommendation_id for j in jobs if j.recommendation_id}
    titles = dict(Recommendation.objects.filter(id__in=rec_ids).values_list("id", "title"))
    actions = []
    for j in jobs:
        merged = j.status == GithubFixJob.Status.MERGED
        actions.append(
            LedgerAction(
                source="github_fix",
                source_id=j.id,
                kind=_fix_kind(j),
                title=_fix_title(j, titles),
                actor=Actor.SIGNALOR,
                status=j.status,
                at=j.created_at,
                # The model keeps no merge time; the last update is when the sync saw it merged.
                live_at=j.updated_at if merged else None,
                live_detail=f"PR #{j.pr_number} merged" if merged and j.pr_number else None,
                target_url=org.url or "",
                evidence_url=j.pr_url,
            )
        )
    return actions


# --- Auto-fix (Shopify / WordPress) ---------------------------------------------

AUTO_FIX_KINDS: dict[str, Kind] = {
    GeoImprovement.ImprovementType.SCHEMA_MARKUP: Kind.SCHEMA_FIX,
    GeoImprovement.ImprovementType.HREFLANG: Kind.TECHNICAL_FIX,
    GeoImprovement.ImprovementType.GEO_META: Kind.TECHNICAL_FIX,
}


def auto_fix_actions(org: Organization, since: datetime) -> list[LedgerAction]:
    """Changes applied directly to the brand's store or CMS."""
    fixes = GeoImprovement.objects.filter(
        analysis_run__organization=org,
        status=GeoImprovement.Status.APPLIED,
        applied_at__gte=since,
    )
    return [
        LedgerAction(
            source="auto_fix",
            source_id=f.id,
            kind=AUTO_FIX_KINDS.get(f.improvement_type, Kind.CONTENT),
            title=f"{f.get_improvement_type_display()}: {f.resource_title}".rstrip(": "),
            actor=Actor.SIGNALOR,
            status=f.status,
            at=f.applied_at,
            live_at=f.applied_at,
            live_detail=f"Applied on {f.provider.title()}" if f.provider else None,
            target_url=org.url or "",
        )
        for f in fixes
    ]


# --- Recommendations the client completed -----------------------------------------

_T = UserAction.ActionType
CLIENT_KINDS: dict[str, Kind] = {
    **dict.fromkeys([_T.ADD_SCHEMA, _T.ADD_ARTICLE_SCHEMA, _T.ADD_FAQ_SCHEMA], Kind.SCHEMA_FIX),
    **dict.fromkeys([_T.ADD_ROBOTS, _T.ADD_SITEMAP, _T.ADD_LLMS_TXT, _T.ENABLE_HTTPS], Kind.TECHNICAL_FIX),
    **dict.fromkeys([_T.CREATE_WIKIPEDIA, _T.ADD_SOCIAL], Kind.LISTING),
    **dict.fromkeys([_T.POST_REDDIT, _T.BUILD_BACKLINKS], Kind.OUTREACH),
}


def client_actions(org: Organization, since: datetime) -> list[LedgerAction]:
    """Recommended tasks the brand's own team marked done."""
    done = [UserAction.ActionStatus.COMPLETED, UserAction.ActionStatus.VERIFIED]
    rows = UserAction.objects.filter(analysis_run__organization=org, status__in=done, completed_at__gte=since)
    return [
        LedgerAction(
            source="user_action",
            source_id=a.id,
            kind=CLIENT_KINDS.get(a.action_type, Kind.CONTENT),
            title=a.title,
            actor=Actor.CLIENT,
            status=a.status,
            at=a.completed_at,
            live_at=a.completed_at,
            live_detail="Score improved" if a.status == UserAction.ActionStatus.VERIFIED else "Marked done",
            target_url=org.url or "",
        )
        for a in rows
    ]


# --- Signals tracker install -------------------------------------------------------

TRACKING_FIX = "signals_tracking_missing"


def _install_job(org: Organization) -> GithubFixJob | None:
    """The latest open or merged GitHub PR that installs the tracker, if any."""
    jobs = GithubFixJob.objects.filter(
        installation__organization=org,
        status__in=[GithubFixJob.Status.OPEN, GithubFixJob.Status.MERGED],
    ).order_by("-id")
    return next((j for j in jobs if TRACKING_FIX in (j.finding_codes or [])), None)


def _tracker_status(live: bool, job: GithubFixJob | None) -> str:
    if live:
        return "receiving"
    return "pr_open" if job and job.status == GithubFixJob.Status.OPEN else "awaiting_install"


def tracker_actions(org: Organization, since: datetime) -> list[LedgerAction]:
    """Installing visit tracking is an action too: waiting until the first visit
    arrives, live from then. Listed while pending, and in the window once live."""
    site = TrackerSite.objects.filter(organization=org).first()
    if site is None or (site.first_event_at and site.first_event_at < since):
        return []
    job = _install_job(org)
    live = site.first_event_at
    return [
        LedgerAction(
            source="tracker",
            source_id=site.id,
            kind=Kind.TECHNICAL_FIX,
            title="Install Signalor visit tracking",
            actor=Actor.SIGNALOR if job else Actor.CLIENT,
            status=_tracker_status(bool(live), job),
            at=job.created_at if job else site.created_at,
            live_at=live,
            live_detail="First visit received" if live else None,
            target_url=org.url or "",
            evidence_url=job.pr_url if job else "",
        )
    ]


ADAPTERS: dict[str, Adapter] = {
    "growth_task": growth_actions,
    "github_fix": github_actions,
    "auto_fix": auto_fix_actions,
    "user_action": client_actions,
    "tracker": tracker_actions,
}
