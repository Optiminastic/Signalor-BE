"""The user roster: who our customers are, with their plan and headline usage.

Identity in Signalor is email-keyed and spread over several tables, so the
roster is the union of:

* the sign-in directory (better-auth) when configured — everyone who signed up;
* ``Subscription``, ``AccountProfile``, ``Organization.owner_email`` and
  non-staff Django ``User`` rows — everyone the backend knows about.

Everything is fetched in a fixed number of bulk queries (no per-user queries),
then filtered/sorted in memory. That is right for the current customer count
(thousands, not millions); past that, the nightly snapshot planned for phase 2
takes over the heavy columns.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from django.db.models import Count, Max, Min, Q, Sum
from django.db.models.functions import Lower
from django.utils import timezone

from apps.accounts.models import PLAN_LIMITS, AccountProfile, Subscription, UsageLimitOverride
from apps.accounts.subscription_utils import is_free_email, is_internal_email
from apps.analyzer.models import AnalysisRun
from apps.organizations.models import Organization

from .auth_directory import get_auth_directory

WINDOW_DAYS = 30
NEAR_LIMIT_PCT = 80.0

PLAN_FILTERS = {"starter", "agency", "pro", "business", "none", "internal"}
STATUS_FILTERS = {"active", "trialing", "past_due", "canceled", "unpaid", "none"}
SORTS = {
    "signed_up": lambda r: r.signed_up_at or datetime.min.replace(tzinfo=timezone.utc),
    "last_active": lambda r: r.last_active_at or datetime.min.replace(tzinfo=timezone.utc),
    "spend": lambda r: r.llm_spend_30d,
    "analyses": lambda r: r.analyses_30d,
    "brands": lambda r: r.brands,
    "budget": lambda r: r.ai_budget_pct or 0.0,
    "email": lambda r: r.email,
}


@dataclass
class UserRow:
    email: str
    name: str = ""
    signed_up_at: datetime | None = None
    last_active_at: datetime | None = None
    email_verified: bool | None = None
    account_type: str = "individual"
    agency_name: str = ""
    is_internal: bool = False
    is_free_email: bool = False
    plan: str = "none"  # effective plan key; "none" = no active subscription
    plan_label: str = "No plan"
    subscription_status: str = "none"
    current_period_end: datetime | None = None
    brands: int = 0
    analyses_30d: int = 0
    llm_spend_30d: float = 0.0
    ai_budget_usd: float | None = None  # None = uncapped
    ai_budget_pct: float | None = None
    overrides: list[str] = field(default_factory=list)
    # True when sign-up time comes from the sign-in record, not inferred from first activity.
    signup_is_recorded: bool = False

    @property
    def near_limit(self) -> bool:
        return self.ai_budget_pct is not None and self.ai_budget_pct >= NEAR_LIMIT_PCT


def _latest(*values: datetime | None) -> datetime | None:
    present = [v for v in values if v is not None]
    return max(present) if present else None


def _earliest(*values: datetime | None) -> datetime | None:
    present = [v for v in values if v is not None]
    return min(present) if present else None


def _active_overrides_by_email() -> dict[str, dict[str, float]]:
    rows = UsageLimitOverride.objects.filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now()))
    out: dict[str, dict[str, float]] = defaultdict(dict)
    for row in rows.values("email", "limit_key", "value"):
        out[row["email"].lower()][row["limit_key"]] = row["value"]
    return out


def resolve_ai_budget(plan: str, is_internal: bool, overrides: dict[str, float]) -> float | None:
    """Bulk twin of ``llm_spend.limit_for`` (kept in parity by a test).
    Returns None when uncapped."""
    if is_internal:
        limit = float(PLAN_LIMITS["business"]["max_llm_spend_usd"])
    elif "max_llm_spend_usd" in overrides:
        limit = float(overrides["max_llm_spend_usd"])
    else:
        limit = float(PLAN_LIMITS.get(plan, PLAN_LIMITS["starter"])["max_llm_spend_usd"])
    return None if limit <= 0 else limit


def build_roster() -> list[UserRow]:
    now = timezone.now()
    since = now - timedelta(days=WINDOW_DAYS)
    directory = get_auth_directory().all_users()

    subs = {s.email.lower(): s for s in Subscription.objects.all()}
    profiles = {p.email.lower(): p for p in AccountProfile.objects.all()}

    from apps.accounts.models import User

    django_users = {
        e.lower()
        for e in User.objects.filter(is_staff=False).exclude(email="").values_list("email", flat=True)
    }

    brand_stats = {
        row["e"]: row
        for row in Organization.objects.annotate(e=Lower("owner_email"))
        .values("e")
        .annotate(n=Count("id"), first=Min("created_at"), last=Max("created_at"))
    }
    run_stats = {
        row["e"]: row
        for row in AnalysisRun.objects.exclude(email="")
        .annotate(e=Lower("email"))
        .values("e")
        .annotate(
            first=Min("created_at"),
            last=Max("created_at"),
            n30=Count("id", filter=Q(created_at__gte=since)),
            spend30=Sum("llm_cost_usd", filter=Q(created_at__gte=since)),
        )
    }
    overrides = _active_overrides_by_email()

    emails = set(directory) | set(subs) | set(profiles) | set(brand_stats) | django_users
    emails.discard("")

    rows: list[UserRow] = []
    for email in emails:
        d = directory.get(email)
        sub = subs.get(email)
        profile = profiles.get(email)
        brands = brand_stats.get(email, {})
        runs = run_stats.get(email, {})
        internal = is_internal_email(email)

        if internal:
            plan, label = "internal", "Internal (unlimited)"
        elif sub and sub.is_active:
            plan, label = sub.plan, PLAN_LIMITS.get(sub.plan, PLAN_LIMITS["starter"])["label"]
        elif sub:
            # Lapsed (past due, cancelled, unpaid): starter limits apply, but staff
            # need to see which plan lapsed; the status pill says why.
            plan, label = "none", PLAN_LIMITS.get(sub.plan, PLAN_LIMITS["starter"])["label"]
        else:
            plan, label = "none", "No plan"

        user_overrides = overrides.get(email, {})
        budget = resolve_ai_budget(
            plan if plan not in {"none", "internal"} else "starter", internal, user_overrides
        )
        spend = float(runs.get("spend30") or 0.0)

        rows.append(
            UserRow(
                email=email,
                name=d.name if d else "",
                signup_is_recorded=bool(d and d.signed_up_at),
                signed_up_at=(d.signed_up_at if d else None)
                or _earliest(
                    sub.created_at if sub else None,
                    profile.created_at if profile else None,
                    brands.get("first"),
                    runs.get("first"),
                ),
                last_active_at=_latest(
                    d.last_session_at if d else None, runs.get("last"), brands.get("last")
                ),
                email_verified=d.email_verified if d else None,
                account_type=profile.account_type if profile else "individual",
                agency_name=profile.agency_name if profile else "",
                is_internal=internal,
                is_free_email=is_free_email(email),
                plan=plan,
                plan_label=label,
                subscription_status=sub.status if sub else "none",
                current_period_end=sub.current_period_end if sub else None,
                brands=int(brands.get("n") or 0),
                analyses_30d=int(runs.get("n30") or 0),
                llm_spend_30d=round(spend, 4),
                ai_budget_usd=budget,
                ai_budget_pct=round(spend / budget * 100, 1) if budget else None,
                overrides=sorted(user_overrides) if not internal else [],
            )
        )
    return rows


def filter_and_sort(
    rows: list[UserRow],
    *,
    q: str = "",
    plan: str = "",
    status: str = "",
    account_type: str = "",
    flag: str = "",
    sort: str = "signed_up",
    descending: bool = True,
) -> list[UserRow]:
    q = q.strip().lower()
    out = rows
    if q:
        out = [r for r in out if q in r.email or q in r.name.lower() or q in r.agency_name.lower()]
    if plan in PLAN_FILTERS:
        out = [r for r in out if r.plan == plan]
    if status in STATUS_FILTERS:
        out = [r for r in out if r.subscription_status == status]
    if account_type in {"individual", "brand", "agency"}:
        out = [r for r in out if r.account_type == account_type]
    if flag == "near_limit":
        out = [r for r in out if r.near_limit]
    elif flag == "overrides":
        out = [r for r in out if r.overrides]
    elif flag == "past_due":
        out = [r for r in out if r.subscription_status in {"past_due", "unpaid"}]
    elif flag == "inactive_30d":
        cutoff = timezone.now() - timedelta(days=WINDOW_DAYS)
        out = [r for r in out if not r.last_active_at or r.last_active_at < cutoff]
    key = SORTS.get(sort, SORTS["signed_up"])
    return sorted(out, key=key, reverse=descending)


def directory_available() -> bool:
    return get_auth_directory().available
