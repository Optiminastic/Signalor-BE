"""Credits & usage for one account: used / allowed / remaining per allowance,
plus the history of what consumed it.

Every number comes from the SAME functions the product uses to allow or block
an action (``subscription_utils`` + ``llm_spend``), so what staff see here is
exactly what gates the customer. Nothing is re-implemented.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import timedelta
from heapq import merge

from django.db.models import Count, Q
from django.utils import timezone

from apps.accounts.models import UsageLimitOverride
from apps.accounts.subscription_utils import (
    QUOTA_WINDOW_DAYS,
    _tracked_prompt_count,
    autofix_generations,
    effective_max_projects,
    get_plan_limits,
    is_internal_email,
    is_plan_limits_enforcement_enabled,
    plan_limits_without_overrides,
    plan_max_projects,
    prompt_allowance,
)
from apps.analyzer.models import AnalysisRun, PromptTrack
from apps.analyzer.services.llm_spend import WINDOW_DAYS as SPEND_WINDOW_DAYS
from apps.analyzer.services.llm_spend import limit_for, spend_since
from apps.organizations.models import Organization

UNCAPPED_BRANDS_THRESHOLD = 1000  # AGENCY_MAX_PROJECTS: "effectively unlimited"


@dataclass
class Meter:
    key: str
    label: str
    used: float
    limit: float | None  # None = uncapped
    plan_limit: float | None  # the plan's own number, before any override
    unit: str  # "count" | "usd"
    window: str
    scope: str  # "account" | "brand"
    brand: str = ""
    override: dict | None = None

    @property
    def remaining(self) -> float | None:
        return None if self.limit is None else max(0.0, self.limit - self.used)

    @property
    def pct(self) -> float | None:
        if self.limit is None:
            return None
        if self.limit <= 0:
            return 100.0
        return round(min(999.0, self.used / self.limit * 100), 1)

    def as_dict(self) -> dict:
        return {**asdict(self), "remaining": self.remaining, "pct": self.pct}


def _cap(value) -> float | None:
    """PLAN_LIMITS convention: 0 means uncapped."""
    number = float(value or 0)
    return None if number <= 0 else number


def _brand_cap(value: int) -> float | None:
    return None if value >= UNCAPPED_BRANDS_THRESHOLD else float(value)


def _override_rows(email: str) -> dict[str, dict]:
    if is_internal_email(email):
        return {}
    now = timezone.now()
    rows = UsageLimitOverride.objects.filter(email=email).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=now)
    )
    return {
        r.limit_key: {
            "value": r.value,
            "reason": r.reason,
            "expires_at": r.expires_at,
            "created_by": r.created_by_email,
            "updated_at": r.updated_at,
        }
        for r in rows
    }


def account_usage(email: str) -> dict:
    now = timezone.now()
    window_start = now - timedelta(days=QUOTA_WINDOW_DAYS)
    limits = get_plan_limits(email)
    plan = plan_limits_without_overrides(email)
    overrides = _override_rows(email)
    brands = list(Organization.objects.filter(owner_email__iexact=email).order_by("created_at"))

    meters: list[Meter] = [
        Meter(
            key="max_brands",
            label="Brands",
            used=len(brands),
            limit=_brand_cap(effective_max_projects(email)),
            plan_limit=_brand_cap(plan_max_projects(email)),
            unit="count",
            window="All time",
            scope="account",
            override=overrides.get("max_brands"),
        ),
        Meter(
            key="max_prompts",
            label="Tracked prompts",
            used=_tracked_prompt_count(email),
            limit=float(prompt_allowance(email)),
            plan_limit=float(plan["max_prompts"]),
            unit="count",
            window="Tracked now",
            scope="account",
            override=overrides.get("max_prompts"),
        ),
        Meter(
            key="max_llm_spend_usd",
            label="AI budget",
            used=round(spend_since(email), 4),
            limit=_cap(limit_for(email)),
            plan_limit=_cap(plan.get("max_llm_spend_usd")),
            unit="usd",
            window=f"Last {SPEND_WINDOW_DAYS} days",
            scope="account",
            override=overrides.get("max_llm_spend_usd"),
        ),
    ]

    per_brand_caps = [
        ("max_analyses_per_month", "Analyses", f"Last {QUOTA_WINDOW_DAYS} days"),
        ("max_autofixes_per_month", "Auto-fixes", f"Last {QUOTA_WINDOW_DAYS} days"),
        ("max_autofixes_per_day", "Auto-fixes today", "Last 24 hours"),
    ]
    brand_ids = [b.id for b in brands]
    analyses = dict(
        AnalysisRun.objects.filter(organization_id__in=brand_ids, created_at__gte=window_start)
        .values_list("organization_id")
        .annotate(n=Count("id"))
    )
    fixes_30d = dict(
        autofix_generations(window_start)
        .filter(analysis_run__organization_id__in=brand_ids)
        .values_list("analysis_run__organization_id")
        .annotate(n=Count("id"))
    )
    fixes_24h = dict(
        autofix_generations(now - timedelta(days=1))
        .filter(analysis_run__organization_id__in=brand_ids)
        .values_list("analysis_run__organization_id")
        .annotate(n=Count("id"))
    )
    used_by_key = {
        "max_analyses_per_month": analyses,
        "max_autofixes_per_month": fixes_30d,
        "max_autofixes_per_day": fixes_24h,
    }
    for brand in brands:
        for key, label, window in per_brand_caps:
            meters.append(
                Meter(
                    key=key,
                    label=label,
                    used=used_by_key[key].get(brand.id, 0),
                    limit=_cap(limits.get(key)),
                    plan_limit=_cap(plan.get(key)),
                    unit="count",
                    window=window,
                    scope="brand",
                    brand=brand.name or brand.slug,
                    override=overrides.get(key),
                )
            )

    return {
        "enforced": is_plan_limits_enforcement_enabled(),
        "is_internal": is_internal_email(email),
        "regenerations_per_fix": {
            "limit": _cap(limits.get("max_autofix_regens")),
            "plan_limit": _cap(plan.get("max_autofix_regens")),
            "override": overrides.get("max_autofix_regens"),
        },
        "meters": [m.as_dict() for m in meters],
    }


# ── Credit history ─────────────────────────────────────────────────────────


def _analysis_events(email: str, limit: int):
    runs = (
        AnalysisRun.objects.filter(email__iexact=email)
        .select_related("organization")
        .order_by("-created_at")[:limit]
    )
    for run in runs:
        yield {
            "at": run.created_at,
            "kind": "analysis",
            "label": "Analysis run",
            "brand": (run.organization.name if run.organization else "") or run.brand_name or run.url,
            "units": 1,
            "unit": "analysis",
            "cost_usd": round(run.llm_cost_usd or 0.0, 4),
            "status": run.status,
        }


def _autofix_events(email: str, limit: int):
    jobs = (
        autofix_generations(timezone.now() - timedelta(days=3650))
        .filter(analysis_run__email__iexact=email)
        .select_related("analysis_run__organization")
        .order_by("-created_at")[:limit]
    )
    for job in jobs:
        org = job.analysis_run.organization if job.analysis_run else None
        yield {
            "at": job.created_at,
            "kind": "autofix",
            "label": f"Auto-fix ({job.fix_type})" if job.fix_type else "Auto-fix",
            "brand": org.name if org else "",
            "units": 1,
            "unit": "auto-fix",
            "cost_usd": None,
            "status": job.status,
        }


def _prompt_events(email: str, limit: int):
    # Prompts are added in batches per analysis; one event per run that added any.
    batches = (
        PromptTrack.objects.filter(analysis_run__email__iexact=email, deleted_at__isnull=True)
        .values("analysis_run_id", "analysis_run__organization__name", "analysis_run__created_at")
        .annotate(n=Count("id"))
        .order_by("-analysis_run__created_at")[:limit]
    )
    for batch in batches:
        yield {
            "at": batch["analysis_run__created_at"],
            "kind": "prompts",
            "label": "Prompts tracked",
            "brand": batch["analysis_run__organization__name"] or "",
            "units": batch["n"],
            "unit": "prompt",
            "cost_usd": None,
            "status": "",
        }


def credit_history(email: str, page: int, page_size: int) -> dict:
    """Newest-first, paginated. Each source contributes at most the rows the
    requested page could need, then the streams are merged by time."""
    need = page * page_size + 1
    streams = [_analysis_events(email, need), _autofix_events(email, need), _prompt_events(email, need)]
    events = list(merge(*streams, key=lambda e: e["at"], reverse=True))
    start = (page - 1) * page_size
    window = events[start : start + page_size]
    return {
        "page": page,
        "page_size": page_size,
        "has_more": len(events) > start + page_size,
        "results": window,
    }
