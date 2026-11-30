"""Refresh a brand's AI mentions: guard the spend, make the paid calls (never inside
a DB transaction), then store the snapshot and its questions in one go."""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import timedelta
from decimal import Decimal

import requests as http
from django.conf import settings
from django.db import transaction
from django.db.models import Q, Sum
from django.utils import timezone

from apps.analyzer._thread_safety import run_in_background_with_status
from apps.analyzer.models import AnalysisRun, Competitor
from apps.integrations.services.dataforseo import DataForSEOError, DataForSEONotConfigured, post_live
from apps.signals.models import AiMentionConfig, AiMentionQuestion, AiMentionSnapshot, TrackerSite

from .calls import Call, build_calls
from .market import Market, domain_of, market_for
from .parse import call_cost, merge_totals, questions_from, totals_from

logger = logging.getLogger(__name__)

CALL_TIMEOUT_SECONDS = 150  # DataForSEO allows up to 120s per Live call
REFRESH_EVERY = timedelta(hours=24)
STALE_AFTER = timedelta(minutes=30)
ACTIVE = [AiMentionSnapshot.Status.QUEUED, AiMentionSnapshot.Status.RUNNING]


class RefreshRefused(Exception):
    """Why a refresh can't start now; `code` maps to the HTTP status."""

    def __init__(self, message: str, code: str):
        super().__init__(message)
        self.code = code  # "not_configured" | "running" | "too_soon" | "budget"


@dataclass
class Brand:
    domain: str
    competitors: list[str]
    market: Market


@dataclass
class Collected:
    totals: dict = field(default_factory=dict)
    questions: list[tuple[str, dict]] = field(default_factory=list)
    cost: Decimal = Decimal(0)
    calls: int = 0
    errors: list[str] = field(default_factory=list)


def is_configured() -> bool:
    return bool(getattr(settings, "DATAFORSEO_LOGIN", "") and getattr(settings, "DATAFORSEO_PASSWORD", ""))


def spent_today() -> Decimal:
    start = timezone.now().replace(hour=0, minute=0, second=0, microsecond=0)
    total = AiMentionSnapshot.objects.filter(created_at__gte=start).aggregate(s=Sum("cost_usd"))["s"]
    return total or Decimal(0)


def budget_usd() -> Decimal:
    return Decimal(str(getattr(settings, "AI_MENTIONS_DAILY_BUDGET_USD", 10)))


def brand_for(org) -> Brand:
    """The brand's domain, its top competitors' domains and its market."""
    run = (
        AnalysisRun.objects.filter(organization=org, status=AnalysisRun.Status.COMPLETE)
        .order_by("-created_at")
        .first()
    )
    urls = (
        Competitor.objects.filter(analysis_run=run).order_by("id").values_list("url", flat=True)
        if run
        else []
    )
    url = org.url or (run.url if run else "")
    return Brand(domain_of(url), [d for d in (domain_of(u) for u in urls) if d], org_market(org, url))


def org_market(org, url: str = "") -> Market:
    """The brand's market, shared by AI mentions and Google Shopping: the chosen one,
    else the site's country, else its tracker currency's, else the US."""
    config = AiMentionConfig.objects.filter(organization=org).first()
    site = TrackerSite.objects.filter(organization=org).first()
    return market_for(
        chosen=config.market if config else "",
        url=url or org.url or "",
        currency=site.currency if site else "",
    )


def check_can_start(org) -> None:
    """Raise RefreshRefused unless a manual refresh may start now."""
    if not is_configured():
        raise RefreshRefused("DataForSEO isn't configured on this server.", "not_configured")
    recent = AiMentionSnapshot.objects.filter(
        organization=org, created_at__gte=timezone.now() - REFRESH_EVERY
    )
    if recent.filter(status__in=ACTIVE, created_at__gte=timezone.now() - STALE_AFTER).exists():
        raise RefreshRefused("A refresh is already running.", "running")
    if recent.filter(~Q(status=AiMentionSnapshot.Status.FAILED) | Q(calls__gt=0)).exists():
        raise RefreshRefused("AI mentions refresh at most once a day.", "too_soon")
    if spent_today() >= budget_usd():
        raise RefreshRefused("Today's AI mentions budget is used up. Try again tomorrow.", "budget")


def _collect_one(call: Call, brand: Brand, got: Collected) -> None:
    body = post_live(call.path, [call.body], timeout=CALL_TIMEOUT_SECONDS, max_retries=0)
    got.calls += 1
    got.cost += call_cost(body)
    if call.purpose == "totals":
        got.totals = merge_totals(got.totals, totals_from(body, brand.domain))
        return
    rows = questions_from(body, brand=brand.domain, competitors=brand.competitors)
    got.questions.extend((call.purpose, row) for row in rows)


def collect(brand: Brand) -> Collected:
    """Make each call; one failing doesn't stop the rest. Stops if the budget runs out."""
    got = Collected()
    for call in build_calls(brand.domain, brand.competitors, brand.market):
        if spent_today() + got.cost >= budget_usd():
            got.errors.append("Stopped early: today's budget was reached.")
            break
        try:
            _collect_one(call, brand, got)
        except DataForSEONotConfigured:
            got.errors.append("DataForSEO isn't configured on this server.")
            break
        except (DataForSEOError, http.RequestException, ValueError) as exc:
            logger.warning("ai mentions: %s call failed: %s", call.purpose, type(exc).__name__)
            got.errors.append(f"{call.purpose} ({call.platform}) failed")
    return got


def _question_rows(snapshot: AiMentionSnapshot, got: Collected) -> list[AiMentionQuestion]:
    seen: set[tuple[str, str, str]] = set()
    rows = []
    for kind, q in got.questions:
        key = (kind, q["platform"], q["question"].lower())
        if key not in seen:
            seen.add(key)
            rows.append(AiMentionQuestion(snapshot=snapshot, kind=kind, **q))
    return rows


def run_refresh(snapshot_id: int) -> None:
    snapshot = AiMentionSnapshot.objects.select_related("organization").get(pk=snapshot_id)
    AiMentionSnapshot.objects.filter(pk=snapshot_id).update(status=AiMentionSnapshot.Status.RUNNING)
    brand = brand_for(snapshot.organization)
    got = collect(brand) if brand.domain else Collected(errors=["The brand has no website URL."])
    status = AiMentionSnapshot.Status.DONE if got.calls else AiMentionSnapshot.Status.FAILED
    with transaction.atomic():
        AiMentionQuestion.objects.bulk_create(_question_rows(snapshot, got))
        AiMentionSnapshot.objects.filter(pk=snapshot_id).update(
            status=status,
            market=brand.market.code,
            brand_domain=brand.domain,
            totals=got.totals,
            calls=got.calls,
            cost_usd=got.cost,
            error="; ".join(got.errors)[:500],
            finished_at=timezone.now(),
        )


def start_refresh(org, *, background: bool = True) -> AiMentionSnapshot:
    """Queue a refresh. The weekly job runs it inline (background=False)."""
    snapshot = AiMentionSnapshot.objects.create(organization=org)
    if not background:
        run_refresh(snapshot.id)
        return snapshot
    run_in_background_with_status(
        model_cls=AiMentionSnapshot,
        instance_id=snapshot.id,
        status_field="status",
        failure_value=AiMentionSnapshot.Status.FAILED,
        work=lambda: run_refresh(snapshot.id),
    )
    return snapshot
