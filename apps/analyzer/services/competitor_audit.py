"""A competitor's website measured like the brand's own (services/geo_pillars/), and the pages
AI cites that name either of them.

Measuring a site costs a few cents of paid lookups, so it starts only when the brand's owner
opens it, is kept a month, and a brand can start only so many a month."""

from __future__ import annotations

import logging
import threading
from datetime import timedelta

from django.conf import settings
from django.db import close_old_connections, transaction
from django.utils import timezone

from core import queue

from ..models import AnalysisRun, Competitor, CompetitorAudit, GeoPillarScore
from ..pipeline.robots_rules import blocking_lines
from . import competitor_compare
from .domain_categories import categorise, normalize, rival_domains
from .geo_pillars import bots, engine, runner
from .geo_pillars.cited import YOU
from .geo_pillars.measures import measure_all
from .page_preview import BLOCKED_MESSAGE
from .prompt_kpis import DEFAULT_DAYS, window_for_days

logger = logging.getLogger("apps")

KEEP_FOR = timedelta(days=30)
GIVE_UP_AFTER = timedelta(minutes=10)
MAX_A_MONTH = 25  # sites one brand can have measured in 30 days


class MonthlyLimitError(Exception):
    """The brand has had its share of paid measurements this month."""


def _fresh(audit: CompetitorAudit) -> bool:
    return (
        audit.measured_at is not None
        and audit.measured_at >= timezone.now() - KEEP_FOR
        and audit.version == engine.VERSION
    )


def _busy(audit: CompetitorAudit) -> bool:
    """Being measured now, or it just failed: trying again straight away would pay twice."""
    recent = audit.started_at >= timezone.now() - GIVE_UP_AFTER
    return recent and audit.status != CompetitorAudit.Status.READY


def start(run: AnalysisRun, competitor: Competitor) -> None:
    """Measure the competitor's site in the background, unless there is a recent result."""
    org = run.organization
    site = normalize(competitor.url or "")
    if org is None or not site or not settings.GEO_PILLARS_ENABLED:
        return
    now = timezone.now()
    with transaction.atomic():
        # Locking the brand makes two tabs opened at once start one measurement, not two.
        type(org).objects.select_for_update().get(pk=org.pk)
        audit = CompetitorAudit.objects.filter(organization=org, site=site).first()
        if audit is not None and (_fresh(audit) or _busy(audit)):
            return
        if (
            CompetitorAudit.objects.filter(organization=org, started_at__gte=now - KEEP_FOR).count()
            >= MAX_A_MONTH
        ):
            raise MonthlyLimitError
        audit, _ = CompetitorAudit.objects.update_or_create(
            organization=org,
            site=site,
            defaults={"name": competitor.name, "status": CompetitorAudit.Status.MEASURING, "started_at": now},
        )
    if queue.is_eager():  # no broker (local dev)
        args = (audit.pk, run.pk, competitor.pk)
        threading.Thread(target=measure_safely, args=args, daemon=True).start()
    elif not queue.send(queue.COMPETITOR_AUDIT, audit.pk, run.pk, competitor.pk):
        CompetitorAudit.objects.filter(pk=audit.pk).update(status=CompetitorAudit.Status.FAILED)


def _in_answers(run: AnalysisRun, competitor: Competitor) -> runner.InAnswers:
    window = window_for_days(DEFAULT_DAYS)
    found = competitor_compare.compare(run, competitor, DEFAULT_DAYS, window, None)
    if not found or not found["answers"]:
        return runner.InAnswers()
    ids = [a["id"] for a in found["answers"]]
    return runner.InAnswers(
        found["rival"]["visibility"],
        competitor_compare.share_of_links(ids, found["rival"]["citations"]),
        len({a["engine"] for a in found["answers"] if a["rival"]}),
    )


def measure(audit_id: int, run_id: int, competitor_id: int) -> None:
    audit = CompetitorAudit.objects.filter(pk=audit_id).first()
    competitor = (
        Competitor.objects.select_related("analysis_run")
        .filter(pk=competitor_id, analysis_run=run_id)
        .first()
    )
    if audit is None or audit.status != CompetitorAudit.Status.MEASURING:
        return  # already done: a redelivered job costs nothing
    if competitor is None:  # a new analysis replaced it meanwhile
        raise LookupError("competitor is gone")
    run = competitor.analysis_run
    found, robots = runner.measure_site(
        competitor.url, competitor.name, runner.tracked_prompts(run), _in_answers(run, competitor)
    )
    result = engine.compute(measure_all(found))
    audit.value = result["value"]
    audit.version = result["version"]
    audit.measured_points = result["measured_points"]
    audit.pillars = result["pillars"]
    audit.pages = [p.row() for p in found.pages]
    audit.bots = found.bots
    audit.robots_rules = blocking_lines(robots, bots.AI_BOTS)
    audit.status = CompetitorAudit.Status.READY
    audit.measured_at = timezone.now()
    audit.save()


def measure_safely(audit_id: int, run_id: int, competitor_id: int) -> None:
    """measure for background use: a failure is logged and shown, never raised."""
    close_old_connections()
    try:
        measure(audit_id, run_id, competitor_id)
    except Exception:
        logger.exception("competitor audit %d failed", audit_id)
        CompetitorAudit.objects.filter(pk=audit_id).update(status=CompetitorAudit.Status.FAILED)
    finally:
        close_old_connections()


def _unread(pages: list[dict]) -> str:
    """ "" when a page was read, else whether the site refused us or just didn't open."""
    if any(p["loads"] for p in pages):
        return ""
    return "blocked" if any(p.get("error") == BLOCKED_MESSAGE for p in pages) else "failed"


def _side(saved: GeoPillarScore | CompetitorAudit | None) -> dict | None:
    if saved is None or not saved.pillars:
        return None
    at = saved.measured_at if isinstance(saved, CompetitorAudit) else saved.updated_at
    return {
        "value": saved.value,
        "pillars": saved.pillars,
        "pages": saved.pages,
        "unread": _unread(saved.pages),
        "bots": saved.bots,
        "robots_rules": saved.robots_rules,
        "measured_at": at,
    }


def _status(audit: CompetitorAudit | None) -> str:
    state = CompetitorAudit.Status
    if audit is None or (audit.status == state.READY and not _fresh(audit)):
        return "none"
    if audit.status == state.MEASURING and not _busy(audit):
        return state.FAILED.value  # the worker died before it could say so
    return audit.status


def payload(run: AnalysisRun, competitor: Competitor) -> dict:
    """Both sites' saved results. Reading never measures anything; ``status`` "none" means the
    owner's visit should start it."""
    audit = CompetitorAudit.objects.filter(
        organization=run.organization, site=normalize(competitor.url or "")
    ).first()
    you = _side(GeoPillarScore.objects.filter(analysis_run=run).first())
    if you:
        geo = ((run.site_audit or {}).get("details") or {}).get("geo")
        you["bots"] = bots.with_site_audit(you["bots"], geo)
    return {
        "status": _status(audit),
        "you": you,
        "rival": _side(audit),
    }


def sources(run: AnalysisRun, competitor: Competitor) -> dict:
    """Pages on other sites that AI cited and that name the brand or this competitor, as read
    after the last analysis. ``ready`` is False until they have been read."""
    saved = GeoPillarScore.objects.filter(analysis_run=run).first()
    cited = saved.cited if saved else {}
    if "naming" not in cited:
        return {"ready": False, "opened": 0, "read_at": None, "pages": []}
    rows = [p for p in cited["naming"] if p["you"] or competitor.name in p["names"]]
    sites = list({normalize(p["site"]) for p in rows})
    types, _ = categorise(sites, {normalize(run.url or "")}, rival_domains(run))
    return {
        "ready": True,
        "opened": cited["opened"],
        "read_at": saved.updated_at,
        "pages": [
            {
                "url": p["url"],
                "site": p["site"],
                "type": types.get(normalize(p["site"])),
                "title": p["title"],
                "answers": p["answers"],
                "you": p["you"],
                "rival": competitor.name in p["names"],
                "your_quote": p["quotes"].get(YOU, ""),
                "rival_quote": p["quotes"].get(competitor.name, ""),
            }
            for p in rows
        ],
    }
