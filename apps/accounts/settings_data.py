"""What the Settings pages show behind the plan's totals: the analyses, the AI answers
collected each day, and what each brand uses. Read-only; every count uses the same rows
as the plan limits, so the detail always adds up to the totals."""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime, timedelta

from django.db.models import Count, Max
from django.utils import timezone

from .subscription_utils import (
    QUOTA_WINDOW_DAYS,
    autofix_generations,
    get_plan_limits,
    is_internal_email,
    tracked_prompts,
)

MAX_RUNS = 200


def _domain(url: str) -> str:
    return (url or "").split("://")[-1].split("/")[0].removeprefix("www.")


def _window_start() -> datetime:
    return timezone.now() - timedelta(days=QUOTA_WINDOW_DAYS)


def _answer_times(org_ids: list[int], start: datetime) -> dict[int, list[datetime]]:
    """When each brand's AI answers were collected, oldest first."""
    from apps.analyzer.models import PromptResult

    rows = (
        PromptResult.objects.filter(
            prompt_track__analysis_run__organization_id__in=org_ids, checked_at__gte=start
        )
        .exclude(response_text="")
        .order_by("checked_at")
        .values_list("prompt_track__analysis_run__organization_id", "checked_at")
    )
    out: dict[int, list[datetime]] = defaultdict(list)
    for org_id, checked_at in rows:
        out[org_id].append(checked_at)
    return out


def _answers_per_run(runs: list, times: dict[int, list[datetime]]) -> Counter:
    """An answer belongs to the brand's latest analysis started before it.

    The answers can't be counted through the run itself: a re-analysis moves the prompts,
    with their past answers, onto the new run."""
    counts: Counter = Counter()
    by_org: dict[int, list] = defaultdict(list)
    for run in sorted(runs, key=lambda r: r.created_at):
        by_org[run.organization_id].append(run)
    for org_id, org_runs in by_org.items():
        for at in times.get(org_id, []):
            started = [r for r in org_runs if r.created_at <= at]
            if started:
                counts[started[-1].id] += 1
    return counts


def _daily(times: dict[int, list[datetime]]) -> list[dict]:
    counts = Counter((at.date().isoformat(), org_id) for org_id, ats in times.items() for at in ats)
    return [{"date": day, "brand_id": org_id, "answers": n} for (day, org_id), n in sorted(counts.items())]


def usage_detail(email: str) -> dict:
    """The analyses that count towards the plan, and the AI answers collected per day."""
    from apps.analyzer.models import AnalysisRun

    start = _window_start()
    runs = list(
        AnalysisRun.objects.filter(email__iexact=email, created_at__gte=start)
        .select_related("organization")
        .defer("llm_logs", "site_audit", "outreach_report", "onboarding_prompts")
        .order_by("-created_at")[:MAX_RUNS]
    )
    brands = {r.organization_id: r.organization for r in runs if r.organization_id}
    times = _answer_times(list(brands), start)
    answers = _answers_per_run([r for r in runs if r.organization_id], times)
    return {
        "window_days": QUOTA_WINDOW_DAYS,
        "start": start.date().isoformat(),
        "end": timezone.now().date().isoformat(),
        "brands": [
            {"id": o.id, "name": o.name, "slug": o.slug, "domain": _domain(o.url)}
            for o in sorted(brands.values(), key=lambda o: o.id)
        ],
        "daily": _daily(times),
        "runs": [
            {
                "slug": r.slug,
                "created_at": r.created_at,
                "status": r.status,
                "brand_id": r.organization_id,
                "brand_name": r.organization.name if r.organization_id else (r.brand_name or _domain(r.url)),
                "answers": answers[r.id],
            }
            for r in runs
        ],
    }


def _visibility(orgs) -> dict[int, dict]:
    """AI visibility per brand, the Overview's own number over its default 30 days."""
    from apps.analyzer.models import AnalysisRun
    from apps.analyzer.services.prompt_kpis import (
        DEFAULT_DAYS,
        visibility_kpi,
        visibility_trend,
        window_for_days,
    )

    latest = (
        AnalysisRun.objects.filter(organization__in=orgs, status=AnalysisRun.Status.COMPLETE)
        .values("organization_id")
        .annotate(run_id=Max("id"))
    )
    runs = AnalysisRun.objects.only("id", "organization_id").in_bulk([r["run_id"] for r in latest])
    window = window_for_days(DEFAULT_DAYS)
    return {
        run.organization_id: {**visibility_kpi(run, window), "trend": visibility_trend(run, window)}
        for run in runs.values()
    }


def _counts(queryset, field: str) -> dict[int, int]:
    return {r[field]: r["n"] for r in queryset.order_by().values(field).annotate(n=Count("id"))}


def _apps(orgs) -> dict[int, list[dict]]:
    from apps.integrations.models import Integration

    out: dict[int, list[dict]] = defaultdict(list)
    for i in Integration.objects.filter(organization__in=orgs, is_active=True).order_by("provider"):
        out[i.organization_id].append(
            {"provider": i.provider, "label": i.get_provider_display(), "connected_at": i.created_at}
        )
    return out


def brands_detail(email: str) -> list[dict]:
    """Every brand the account owns: its result, what it uses of the plan, and its setup."""
    from apps.analyzer.models import AnalysisRun, ScheduledAnalysis
    from apps.organizations.models import BrandProfile, Organization

    orgs = list(Organization.objects.filter(owner_email__iexact=email).order_by("created_at"))
    start = _window_start()
    limits = {} if is_internal_email(email) else get_plan_limits(email)
    visibility = _visibility(orgs)
    prompts = _counts(tracked_prompts(email), "analysis_run__organization_id")
    analyses = _counts(
        AnalysisRun.objects.filter(organization__in=orgs, created_at__gte=start), "organization_id"
    )
    fixes = _counts(
        autofix_generations(start).filter(analysis_run__organization__in=orgs),
        "analysis_run__organization_id",
    )
    last_run = dict(
        AnalysisRun.objects.filter(organization__in=orgs, status=AnalysisRun.Status.COMPLETE)
        .order_by()
        .values("organization_id")
        .annotate(at=Max("created_at"))
        .values_list("organization_id", "at")
    )
    schedules = {s.organization_id: s for s in ScheduledAnalysis.objects.filter(organization__in=orgs)}
    profiles = dict(
        BrandProfile.objects.filter(organization__in=orgs).values_list("organization_id", "status")
    )
    apps = _apps(orgs)

    def row(org) -> dict:
        schedule = schedules.get(org.id)
        running = schedule is not None and schedule.is_active
        kpi = visibility.get(org.id) or {"value": None, "change": None, "trend": []}
        return {
            "id": org.id,
            "slug": org.slug,
            "name": org.name,
            "domain": _domain(org.url),
            "visibility": kpi["value"],
            "visibility_change": kpi["change"],
            "visibility_trend": kpi["trend"],
            "prompts": prompts.get(org.id, 0),
            "analyses": analyses.get(org.id, 0),
            # 0 = no limit, like the usage endpoint.
            "analyses_limit": int(limits.get("max_analyses_per_month", 0) or 0),
            "autofixes": fixes.get(org.id, 0),
            "autofixes_limit": int(limits.get("max_autofixes_per_month", 0) or 0),
            "last_analysis_at": last_run.get(org.id),
            "next_analysis_at": schedule.next_run_at if running else None,
            "frequency": schedule.frequency if running else "",
            "apps": apps.get(org.id, []),
            "profile_status": profiles.get(org.id, ""),
        }

    return [row(org) for org in orgs]
