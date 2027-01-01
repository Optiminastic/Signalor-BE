"""Measure a run's ten GEO pillars and save them, once per analysis.

Runs in the background after an analysis: it reads up to ten pages, makes one cheap model
call and, at most once a month per site, looks up backlinks and brand mentions (paid). Reading the result
(payload) never measures or spends anything."""

from __future__ import annotations

import logging
import threading
from dataclasses import asdict, dataclass
from datetime import date, timedelta

from django.conf import settings
from django.db import close_old_connections
from django.db.models import QuerySet
from django.utils import timezone

from core import queue

from ...models import AnalysisRun, BacklinkSnapshot, GeoPillarScore
from ...pipeline.crawler import fetch_file_content
from ...pipeline.robots_rules import blocking_lines
from ..domain_rating import normalize_domain, rank_to_rating
from ..prompt_kpis import DEFAULT_DAYS, latest_answers, prompt_kpis, window_for_days
from . import bots, cited, engine, mentions
from .measures import Signals, measure_all
from .offsite import Brand, Offsite, collect, context_words, own_profiles, written_name
from .pages import PageFacts, clean, host, read_site
from .prompts import coverage
from .sitemap import read_sitemap

logger = logging.getLogger("apps")

AUTHORITY_MAX_AGE = timedelta(days=30)
OUTSIDE_MAX_AGE = timedelta(days=30)
MEASURING_FOR = timedelta(minutes=10)
MAX_PROMPTS = 20


def authority(url: str) -> dict | None:
    """Domain rating and referring domains, at most a month old; None when unavailable."""
    domain = normalize_domain(url)
    if settings.DEBUG and getattr(settings, "DATAFORSEO_DEMO", False):
        return None  # made-up local numbers must never become a score
    snap = BacklinkSnapshot.objects.filter(
        domain=domain, fetched_at__gte=timezone.now() - AUTHORITY_MAX_AGE
    ).first()
    if snap is None:
        if not (settings.DATAFORSEO_LOGIN and settings.DATAFORSEO_PASSWORD):
            return None
        from apps.integrations.services.dataforseo import fetch_domain_metrics

        try:
            found = fetch_domain_metrics([domain]).get(domain)
        except Exception as exc:  # out of credit or down: the pillar is left out
            logger.warning("geo pillars: backlink lookup failed for %s: %s", domain, exc)
            return None
        if not found:
            return None
        snap, _ = BacklinkSnapshot.objects.update_or_create(
            domain=domain, defaults={k: found[k] for k in ("rank", "referring_domains", "backlinks")}
        )
    return {"rating": rank_to_rating(snap.rank), "referring_domains": snap.referring_domains}


def _recent_outside(domain: str, name: str) -> QuerySet[GeoPillarScore]:
    """Lookups less than a month old. Ones from before pages were kept are looked up again."""
    return GeoPillarScore.objects.filter(
        site=domain,
        offsite_at__gte=timezone.now() - OUTSIDE_MAX_AGE,
        offsite__brand=name,
        offsite__has_key="pages",
    )


def outside(brand: Brand) -> Offsite:
    """What the web says about the brand, looked up at most once a month per site."""
    saved = _recent_outside(brand.domain, brand.name).order_by("-offsite_at").first()
    if saved is not None:
        return Offsite(**{k: v for k, v in saved.offsite.items() if k in Offsite.__dataclass_fields__})
    return collect(brand)


def _brand(run: AnalysisRun) -> str:
    return run.brand_name or (run.organization.name if run.organization else "") or normalize_domain(run.url)


def _with_sitemap_dates(pages: list[PageFacts], listed: dict[str, date | None]) -> None:
    """A page that shows no date gets the one its sitemap gives."""
    dates = {clean(url): day for url, day in listed.items() if day}
    for page in pages:
        page.updated = page.updated or dates.get(clean(page.url))


def _outside_brand(url: str, name: str, pages: list[PageFacts], prompts: list[str]) -> Brand:
    """The brand as others write about it. When its site can't be read, the buyer prompts say what
    it does; without either, a one-word name matches nothing and every count would be a false 0."""
    read = [p for p in pages if p.ok]
    about = " ".join(f"{p.about} {p.h1}" for p in read[:3]) or " ".join(prompts)
    links = [u for p in read for u in p.profile_urls]
    name = written_name(name, [n for p in read for n in p.schema_names])
    return Brand(name, host(url), context_words(about, name), own_profiles(links))


@dataclass(frozen=True)
class InAnswers:
    """How a site does in the brand's tracked AI answers. None = no answers yet."""

    visibility: float | None = None
    citation_share: float | None = None
    engines_naming: int | None = None


def measure_site(url: str, name: str, prompts: list[str], in_answers: InAnswers) -> tuple[Signals, str]:
    """(everything measured about a site, its robots.txt)."""
    robots = bots.read_robots(url)
    listed = read_sitemap(url, robots or "")
    pages = read_site(url, brand=name, prompts=prompts, listed=listed)
    _with_sitemap_dates(pages, listed)
    read = [p for p in pages if p.ok]
    covered = coverage(prompts, read, list(listed))
    found = Signals(
        brand=name,
        pages=pages,
        bots=bots.check(url, robots),
        sitemap=bool(listed) if read else None,
        authority=authority(url),
        offsite=outside(_outside_brand(url, name, pages, prompts)),
        prompt_match=covered.match,
        prompt_pages=covered.own_page,
        prompts=len(prompts),
        visibility=in_answers.visibility,
        citation_share=in_answers.citation_share,
        engines_naming=in_answers.engines_naming,
    )
    return found, robots or ""


def tracked_prompts(run: AnalysisRun) -> list[str]:
    tracks = run.prompt_tracks.filter(deleted_at__isnull=True).order_by("id")
    return list(tracks.values_list("prompt_text", flat=True)[:MAX_PROMPTS])


def _own_answers(run: AnalysisRun) -> InAnswers:
    window = window_for_days(DEFAULT_DAYS)
    ids = list(run.prompt_tracks.filter(deleted_at__isnull=True).values_list("id", flat=True))
    answers = latest_answers(ids, window)
    if not answers:  # "not measured", which the KPI itself reports as 0
        return InAnswers()
    kpis = prompt_kpis(run, window)
    return InAnswers(
        kpis["ai_visibility"]["value"],
        kpis["citation_share"]["value"],
        len({a["engine"] for a in answers if a["brand_mentioned"]}),
    )


def _offsite_fields(run: AnalysisRun, found: Signals) -> dict:
    """What to keep so the next analysis can reuse it. A lookup where paid or searched parts
    failed is not kept, so it is tried again next time."""
    off = found.offsite
    domain = host(run.url)
    kept = _recent_outside(domain, off.brand).order_by("offsite_at")
    reused = kept.values_list("offsite_at", flat=True).first()
    whole = off.sites is not None and None not in off.platforms.values() and bool(off.platforms)
    return {
        "site": domain,
        "offsite": asdict(off),
        "offsite_at": reused or (timezone.now() if whole else None),
    }


def score_run(run_id: int, *, force: bool = False) -> GeoPillarScore | None:
    """Measure and save. A run already scored is left alone, so a redelivered job is free."""
    run = AnalysisRun.objects.select_related("organization").filter(pk=run_id).first()
    if run is None:
        return None
    saved = GeoPillarScore.objects.filter(analysis_run=run).first()
    if saved is not None and saved.version == engine.VERSION and not force:
        return saved
    found, robots = measure_site(run.url, _brand(run), tracked_prompts(run), _own_answers(run))
    llms_txt = bool(fetch_file_content(run.url, "llms.txt"))
    result = engine.compute(measure_all(found))
    score, _ = GeoPillarScore.objects.update_or_create(
        analysis_run=run,
        defaults={
            "value": result["value"],
            "version": result["version"],
            "measured_points": result["measured_points"],
            "pillars": result["pillars"],
            "pages": [p.row() for p in found.pages],
            "bots": found.bots,
            "llms_txt": llms_txt if found.read else None,
            "robots_rules": blocking_lines(robots, bots.AI_BOTS),
            **_offsite_fields(run, found),
        },
    )
    _check_cited(run, score, found)
    return score


def _check_cited(run: AnalysisRun, score: GeoPillarScore, found: Signals) -> None:
    """Open the pages AI cites. After the score is saved, so a failure here never loses it."""
    prompts = tracked_prompts(run)
    if not found.read and not prompts:
        return  # nothing says what the brand does, so a one-word name can't be told apart
    try:
        score.cited = cited.check(run, _outside_brand(run.url, found.brand, found.pages, prompts))
        score.save(update_fields=["cited"])
    except Exception:
        logger.exception("geo pillars: cited pages check failed for run %d", run.pk)


def score_run_safely(run_id: int) -> None:
    """score_run for background use: a failure is logged, never raised."""
    close_old_connections()
    try:
        score_run(run_id)
    except Exception:
        logger.exception("geo pillars failed for run %d", run_id)
    finally:
        close_old_connections()


def kickoff(run_id: int) -> None:
    """Start measuring in the background. Never delays or fails the analysis."""
    if not settings.GEO_PILLARS_ENABLED:
        return
    if queue.is_eager():  # no broker (local dev)
        threading.Thread(target=score_run_safely, args=(run_id,), daemon=True).start()
    else:
        queue.send(queue.GEO_PILLARS, run_id)


def _mentions(offsite: dict) -> dict | None:
    """Where the brand is mentioned; None until it has been looked up."""
    if "pages" not in offsite:
        return None
    wiki = offsite.get("wikidata") is not None
    checked = {p: n is not None for p, n in (offsite.get("platforms") or {}).items()}
    checked |= {p: p not in (offsite.get("unlisted") or []) for p in mentions.SOCIAL}
    checked |= {mentions.WIKIDATA: wiki, mentions.WIKIPEDIA: wiki}
    return {"pages": offsite["pages"], "places": mentions.places(offsite["pages"], checked)}


def payload(run: AnalysisRun) -> dict:
    """The saved pillars for the API; every pillar listed, unscored, when there are none yet."""
    saved = GeoPillarScore.objects.filter(analysis_run=run).first()
    if saved is None:
        recent = run.updated_at >= timezone.now() - MEASURING_FOR
        blank = engine.compute({})
        return {
            "status": "measuring" if recent and settings.GEO_PILLARS_ENABLED else "none",
            "value": None,
            "measured_points": 0,
            "pages_read": 0,
            "pillars": [{**p, "reason": "Measured at your next analysis."} for p in blank["pillars"]],
            "mentions": None,
            "cited": None,
            "bots": [],
            "llms_txt": None,
            "measured_at": None,
        }
    geo = ((run.site_audit or {}).get("details") or {}).get("geo")
    llms = saved.llms_txt
    if llms is None:
        llms = ((geo or {}).get("llms_txt") or {}).get("found")
    return {
        "status": "ready",
        # A few points from outside the site are not a score for the site.
        "value": saved.value if any(p.get("loads") for p in saved.pages) else None,
        "measured_points": saved.measured_points,
        "pages_read": sum(1 for p in saved.pages if p.get("loads")),
        "pillars": saved.pillars,
        "mentions": _mentions(saved.offsite),
        "cited": {k: v for k, v in saved.cited.items() if k != "naming"} or None,
        "bots": bots.with_site_audit(saved.bots, geo),
        "llms_txt": llms,
        "measured_at": saved.updated_at.isoformat(),
    }
