"""Customer insights for the console's user page: health, setup, usage, results, problems, billing, source.

Read-only and staff-only (served inside the audited user detail). Nothing here returns
tokens, payment ids or customer content: counts, statuses, dates and short error text.
"""

from __future__ import annotations

from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from apps.accounts.models import AgencyMembership, EnterpriseLead, GrowthLead, InvoiceRecord
from apps.analyzer.models import AnalysisRun, AutoFixJob, PromptResult, PromptTrack, UserAction
from apps.integrations.models import Integration
from apps.organizations.models import BrandProfile, Organization

WINDOW = timedelta(days=30)
PROBLEM_WINDOW = timedelta(days=90)
INACTIVE_DAYS = 14
NEW_ACCOUNT_DAYS = 7
MAX_PROBLEMS = 25
ERROR_CHARS = 300

# Platforms the auto-fix agent can push changes through.
FIX_PROVIDERS = {"wordpress", "woocommerce", "shopify", "webflow", "github"}
DONE_ACTIONS = ("completed", "verified")


def _short(text: str) -> str:
    return (text or "").strip()[:ERROR_CHARS]


def _is_failed_payment(status: str) -> bool:
    s = (status or "").lower()
    return "fail" in s or "declin" in s


def _is_refund(status: str) -> bool:
    return "refund" in (status or "").lower()


def _setup_steps(org: Organization, ctx: dict) -> list[dict]:
    providers = ctx["providers"].get(org.id, set())
    steps = [
        ("analysis", "Ran first analysis", org.id in ctx["complete_orgs"]),
        ("google_analytics", "Connected Google Analytics", "google_analytics" in providers),
        ("search_console", "Connected Search Console", "google_search_console" in providers),
        ("brand_profile", "Approved brand profile", org.id in ctx["approved_profiles"]),
        ("custom_prompt", "Tracked own prompt", org.id in ctx["custom_prompt_orgs"]),
        ("auto_fix", "Connected site for auto-fix", bool(providers & FIX_PROVIDERS)),
        ("first_action", "Completed first action", ctx["actions"].get(org.id, {}).get("done", 0) > 0),
    ]
    if ctx["is_agency"]:
        steps.append(("invite", "Invited a teammate", ctx["has_team"]))
    return [{"id": i, "label": label, "done": done} for i, label, done in steps]


def _mention_rate(run_id: int | None) -> float | None:
    if run_id is None:
        return None
    agg = PromptResult.objects.filter(prompt_track__analysis_run_id=run_id).aggregate(
        total=Count("id"), hit=Count("id", filter=Q(brand_mentioned=True))
    )
    return round(agg["hit"] / agg["total"] * 100, 1) if agg["total"] else None


def _results(org_id: int, runs: list[AnalysisRun], now) -> dict:
    complete = [r for r in runs if r.status == "complete"]
    latest = complete[0] if complete else None
    month_ago = next((r for r in complete if r.created_at <= now - WINDOW), None)
    first = complete[-1] if complete else None
    return {
        "score": latest.composite_score if latest else None,
        "score_30d_ago": month_ago.composite_score if month_ago else None,
        "first_score": first.composite_score if first else None,
        "mention_rate": _mention_rate(latest.id if latest else None),
        "mention_rate_first": _mention_rate(first.id) if first and first is not latest else None,
        "prompts_tracked": PromptTrack.objects.filter(analysis_run_id=latest.id).count() if latest else 0,
    }


def _context(email: str, orgs: list[Organization], account_type: str) -> dict:
    ids = [o.id for o in orgs]
    providers: dict[int, set[str]] = {}
    integrations: dict[int, list[dict]] = {}
    for integ in Integration.objects.filter(organization_id__in=ids).order_by("provider"):
        if integ.is_active:
            providers.setdefault(integ.organization_id, set()).add(integ.provider)
        integrations.setdefault(integ.organization_id, []).append(
            {
                "provider": integ.provider,
                "label": integ.get_provider_display(),
                "active": integ.is_active,
                "connected_at": integ.created_at,
            }
        )
    actions = {
        row["analysis_run__organization_id"]: row
        for row in UserAction.objects.filter(analysis_run__organization_id__in=ids)
        .values("analysis_run__organization_id")
        .annotate(
            done=Count("id", filter=Q(status__in=DONE_ACTIONS)),
            verified=Count("id", filter=Q(status="verified")),
            open=Count("id", filter=~Q(status__in=DONE_ACTIONS)),
        )
    }
    return {
        "providers": providers,
        "integrations": integrations,
        "actions": actions,
        "complete_orgs": set(
            AnalysisRun.objects.filter(organization_id__in=ids, status="complete").values_list(
                "organization_id", flat=True
            )
        ),
        "approved_profiles": set(
            BrandProfile.objects.filter(organization_id__in=ids, status="approved").values_list(
                "organization_id", flat=True
            )
        ),
        "custom_prompt_orgs": set(
            PromptTrack.objects.filter(analysis_run__organization_id__in=ids, is_custom=True).values_list(
                "analysis_run__organization_id", flat=True
            )
        ),
        "is_agency": account_type == "agency",
        "has_team": AgencyMembership.objects.filter(agency_email__iexact=email).exists(),
    }


def _brand_rows(orgs: list[Organization], ctx: dict, now) -> list[dict]:
    from apps.growth_agent.models import GrowthProgram

    ids = [o.id for o in orgs]
    runs: dict[int, list[AnalysisRun]] = {}
    for run in (
        AnalysisRun.objects.filter(organization_id__in=ids)
        .only("id", "organization_id", "status", "composite_score", "created_at")
        .order_by("-created_at")
    ):
        runs.setdefault(run.organization_id, []).append(run)
    programs = {
        p["organization_id"]: p
        for p in GrowthProgram.objects.filter(organization_id__in=ids).values(
            "organization_id", "status", "kill_switch"
        )
    }
    rows = []
    for org in orgs:
        org_runs = runs.get(org.id, [])
        steps = _setup_steps(org, ctx)
        acts = ctx["actions"].get(org.id, {})
        program = programs.get(org.id)
        rows.append(
            {
                "name": org.name or org.slug,
                "slug": org.slug,
                "url": org.url,
                "setup": {"steps": steps, "done": sum(s["done"] for s in steps), "total": len(steps)},
                "integrations": ctx["integrations"].get(org.id, []),
                "usage": {
                    "runs_30d": sum(1 for r in org_runs if r.created_at >= now - WINDOW),
                    "runs_prev_30d": sum(
                        1 for r in org_runs if now - 2 * WINDOW <= r.created_at < now - WINDOW
                    ),
                    "actions_done": acts.get("done", 0),
                    "actions_verified": acts.get("verified", 0),
                    "actions_open": acts.get("open", 0),
                    "growth_agent": (
                        ("kill_switch" if program["kill_switch"] else program["status"]) if program else None
                    ),
                },
                "results": _results(org.id, org_runs, now),
            }
        )
    return rows


def _problems(
    email: str, orgs: list[Organization], ctx: dict, invoices: list[InvoiceRecord], now
) -> list[dict]:
    since = now - PROBLEM_WINDOW
    names = {o.id: o.name or o.slug for o in orgs}
    out = [
        {
            "at": run.created_at,
            "kind": "analysis",
            "brand": names.get(run.organization_id, ""),
            "text": "Analysis failed",
            "detail": _short(run.error_message),
        }
        for run in AnalysisRun.objects.filter(
            email__iexact=email, status="failed", created_at__gte=since
        ).only("organization_id", "created_at", "error_message")
    ]
    out += [
        {
            "at": job.created_at,
            "kind": "autofix",
            "brand": names.get(job.analysis_run.organization_id, ""),
            "text": f"Auto-fix failed ({job.fix_type})",
            "detail": _short(job.error_message),
        }
        for job in AutoFixJob.objects.filter(
            analysis_run__email__iexact=email, status="failed", created_at__gte=since
        ).select_related("analysis_run")
    ]
    for org_id, rows in ctx["integrations"].items():
        for integ in rows:
            if not integ["active"]:
                out.append(
                    {
                        "at": integ["connected_at"],
                        "kind": "integration",
                        "brand": names.get(org_id, ""),
                        "text": f"{integ['label']} disconnected",
                        "detail": "",
                    }
                )
    out += [
        {
            "at": inv.created_at,
            "kind": "payment",
            "brand": "",
            "text": f"Payment {inv.status}",
            "detail": f"{inv.amount} {inv.currency.upper()}",
        }
        for inv in invoices
        if _is_failed_payment(inv.status) and inv.created_at >= since
    ]
    out.sort(key=lambda p: p["at"] or now, reverse=True)
    return out[:MAX_PROBLEMS]


def _billing(subscription: dict | None, invoices: list[InvoiceRecord], now) -> dict:
    paid = [i for i in invoices if not _is_failed_payment(i.status) and not _is_refund(i.status)]
    return {
        "renews_at": subscription["current_period_end"]
        if subscription and subscription["is_active"]
        else None,
        "failed_payments_30d": sum(
            1 for i in invoices if _is_failed_payment(i.status) and i.created_at >= now - WINDOW
        ),
        "failed_payments_total": sum(1 for i in invoices if _is_failed_payment(i.status)),
        "refunds": sum(1 for i in invoices if _is_refund(i.status)),
        "last_payment_at": paid[0].created_at if paid else None,
    }


def _source(email: str) -> dict:
    from apps.referrals.models import Referral

    ref = Referral.objects.filter(referee_email__iexact=email).first()
    leads = [
        {"kind": "enterprise", "created_at": lead.created_at, "status": lead.status}
        for lead in EnterpriseLead.objects.filter(email__iexact=email).order_by("-created_at")[:5]
    ] + [
        {"kind": "growth", "created_at": lead.created_at, "status": lead.status}
        for lead in GrowthLead.objects.filter(email__iexact=email).order_by("-created_at")[:5]
    ]
    return {
        "referral": {"referrer_email": ref.referrer_email, "code": ref.code_used, "status": ref.status}
        if ref
        else None,
        "leads": sorted(leads, key=lambda lead: lead["created_at"], reverse=True),
    }


def _health(*, subscription, signed_up_at, last_active, brands, billing, problems, now) -> dict:
    if subscription and not subscription["is_active"] and subscription.get("deactivated_at"):
        return {"status": "churned", "reasons": ["Subscription deactivated"]}
    reasons = []
    if last_active is None or (now - last_active).days >= INACTIVE_DAYS:
        days = (now - last_active).days if last_active else None
        reasons.append(f"No activity for {days} days" if days is not None else "Never active")
    runs_now = sum(b["usage"]["runs_30d"] for b in brands)
    runs_before = sum(b["usage"]["runs_prev_30d"] for b in brands)
    if runs_before >= 2 and runs_now < runs_before / 2:
        reasons.append(f"Analyses down from {runs_before} to {runs_now} in 30 days")
    if billing["failed_payments_30d"]:
        reasons.append("Failed payment in the last 30 days")
    if subscription and subscription["status"] in ("past_due", "unpaid", "on_hold"):
        reasons.append(f"Subscription {subscription['status'].replace('_', ' ')}")
    is_new = signed_up_at is not None and (now - signed_up_at).days < NEW_ACCOUNT_DAYS
    best_setup = max((b["setup"]["done"] for b in brands), default=0)
    if not is_new and best_setup < 3:
        reasons.append(f"Setup stuck at {best_setup} steps")
    if any(p["kind"] == "integration" for p in problems):
        reasons.append("An integration is disconnected")
    if reasons:
        return {"status": "at_risk", "reasons": reasons}
    return {"status": "new" if is_new else "healthy", "reasons": []}


def user_insights(
    email: str, *, account_type: str, subscription: dict | None, signed_up_at, last_active
) -> dict:
    now = timezone.now()
    orgs = list(Organization.objects.filter(owner_email__iexact=email).order_by("created_at"))
    ctx = _context(email, orgs, account_type)
    invoices = list(InvoiceRecord.objects.filter(email__iexact=email).order_by("-created_at"))
    brands = _brand_rows(orgs, ctx, now)
    problems = _problems(email, orgs, ctx, invoices, now)
    billing = _billing(subscription, invoices, now)
    best = max(brands, key=lambda b: b["setup"]["done"], default=None)
    return {
        "health": _health(
            subscription=subscription,
            signed_up_at=signed_up_at,
            last_active=last_active,
            brands=brands,
            billing=billing,
            problems=problems,
            now=now,
        ),
        "setup_summary": {"done": best["setup"]["done"], "total": best["setup"]["total"]} if best else None,
        "brands": brands,
        "problems": problems,
        "billing": billing,
        "source": _source(email),
    }
