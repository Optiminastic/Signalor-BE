"""Run a signalor.ai analysis on the Site Audit engine (docs/site-audit/PLAN.md).

Writes what the rest of the product reads: the run's RunScore, progress and Overview JSON,
its Competitor rows and its Recommendation rows. Actions are created from those
recommendations by action_sync when the actions or plan page is opened, as before.
"""

from __future__ import annotations

import logging

from django.db import transaction
from django.utils import timezone

from core.llm import usage

from .. import plan_schedule
from ..models import (
    AnalysisRun,
    Competitor,
    PromptCitation,
    PromptResult,
    PromptTrack,
    Recommendation,
    RunScore,
)
from ..pipeline.citations import classify, competitor_hosts_for_run, host_of
from ..services import competitor_choices
from ..services.geo_pillars import runner as geo_pillars
from ..services.score_engine import ScoreInputs, compute_score
from . import brand_setup, live_jobs, mapping, rivals, tone, wording
from .client import SiteAuditClient, SiteAuditError

logger = logging.getLogger("apps")

START_PROGRESS = 2


def _owner_email(run: AnalysisRun) -> str:
    organization = run.organization
    return (organization.owner_email if organization else run.email) or ""


def _on_progress(run_id: int):
    """Mirror the audit's percent and running engines onto the run, for the progress bar."""

    def update(snap: dict) -> None:
        percent, phase = mapping.progress(snap)
        live_jobs.save(run_id, snap)
        # update(), not save(): only these columns, so nothing else on the row is overwritten.
        AnalysisRun.objects.filter(pk=run_id).update(
            status=AnalysisRun.Status.ANALYZING,
            progress=max(START_PROGRESS, min(percent, 99)),
            phase=phase[:140],
        )

    return update


# How the Site Audit's AI work is named in the usage meter (read by accounts.ai_usage).
USAGE_PREFIX = "site audit: "


def _prompts_costs(snap: dict) -> dict:
    return ((snap.get("prompts") or {}).get("result") or {}).get("costs") or {}


def _prompts_cost(snap: dict) -> float:
    return float(_prompts_costs(snap).get("total_usd") or 0.0)


def save_results(run: AnalysisRun, snap: dict) -> None:
    """Replace this run's competitors, prompts and recommendations with the audit's.

    Findings the catalogue does not cover get plain wording first (wording.py, which may
    ask the model), so that call happens before the transaction opens. So does the
    check of which named brands are direct competitors (rivals.py) and the reading of
    each answer's tone (tone.py).
    """
    recs = wording.reword(mapping.recommendations(snap))
    direct = None  # the owner's own list is measured as is
    if not (snap.get("options") or {}).get("competitors"):
        direct = rivals.direct_competitors(snap, [c["name"] for c in mapping.competitors(snap)])
    brand = run.brand_name or mapping.overview(snap).get("brand") or ""
    tones = tone.answer_tones(run, brand, mapping.prompt_answers(snap))
    _write_results(run, snap, recs, direct=direct, tones=tones)
    # The service asks the AI engines itself, so those calls never pass our own meter.
    steps = _prompts_costs(snap).get("by_step") or {}
    usage.record_service_totals(run, steps, prefix=USAGE_PREFIX, feature="visibility")


@transaction.atomic
def _write_results(
    run: AnalysisRun, snap: dict, recs: list[dict], *, direct: set[str] | None, tones: tone.Tones
) -> None:
    """All of it in one transaction; replacing (not adding) keeps a retried task from writing twice."""
    run.recommendations.all().delete()
    run.competitors.all().delete()
    run.prompt_tracks.filter(is_custom=False).delete()  # the user's own prompts stay
    Recommendation.objects.bulk_create([Recommendation(analysis_run=run, **rec) for rec in recs])
    Competitor.objects.bulk_create(
        [
            Competitor(
                analysis_run=run, name=c["name"], url=c["url"], relevance_score=round(c["visibility"] or 0)
            )
            for c in competitor_choices.apply(
                run.organization, rivals.keep_direct(mapping.competitors(snap), direct)
            )
        ]
    )
    save_prompts(run, snap, tones)  # after competitors: citations are classified against them
    overview = tone.with_sentiment(mapping.overview(snap), tones)
    if overview.get("leaderboard"):
        overview["leaderboard"] = competitor_choices.without_removed(
            run.organization, rivals.keep_direct(overview["leaderboard"], direct)
        )
    save_score(run, overview)
    # Full engine results ride along under "details"; the Overview endpoint leaves them out.
    # The job id stays under "details" (never sent to the page); the brand's next run
    # compares with this job only.
    run.site_audit = {**overview, "details": {**mapping.details(snap), "job_id": snap.get("id") or ""}}
    if not run.brand_name and overview.get("brand"):
        run.brand_name = overview["brand"][:255]
    run.llm_cost_usd = _prompts_cost(snap)
    run.status = AnalysisRun.Status.COMPLETE
    run.progress = 100
    run.phase = ""
    run.error_message = ""
    # Recommendations are saved, so Actions are ready (they are created from them on
    # demand): Slack, webhooks and the digest may fire now, as in the legacy pipeline.
    run.actions_ready_at = timezone.now()
    run.save()


def save_prompts(run: AnalysisRun, snap: dict, tones: tone.Tones) -> None:
    """Prompt Rank's prompts and answers as PromptTrack / PromptResult / PromptCitation rows.

    The same tables the legacy pipeline fills, so the Prompt Tracker and everything else
    that reads prompts shows the Site Audit's. Citations are classified with the legacy
    helpers (pipeline/citations.py), so brand and competitor flags mean the same thing.
    """
    brand_host = host_of(run.url)
    rivals = competitor_hosts_for_run(run)
    for item in mapping.prompt_answers(snap):
        track = PromptTrack.objects.create(
            analysis_run=run, prompt_text=item["prompt"], intent=item["intent"]
        )
        for answer in item["answers"]:
            result = PromptResult.objects.create(
                prompt_track=track,
                engine=answer["engine"],
                response_text=answer["text"],
                brand_mentioned=bool(answer["position"]),
                rank_position=answer["position"] or 0,
                sentiment=tones.get((item["prompt"], answer["engine"]), PromptResult.Sentiment.NEUTRAL),
            )
            citations = []
            for position, url in enumerate(answer["sources"], start=1):
                is_brand, is_competitor = classify(url, brand_host, rivals)
                citations.append(
                    PromptCitation(
                        prompt_result=result,
                        url=url[:2048],
                        domain=host_of(url),
                        position=position,
                        is_brand=is_brand,
                        is_competitor=is_competitor,
                    )
                )
            PromptCitation.objects.bulk_create(citations)


def save_score(run: AnalysisRun, overview: dict) -> RunScore:
    """The Signalor score from the Site Audit's KPIs, by the same engine as every other run.

    services/score_engine.py turns AI visibility, share of voice, citation share and
    sentiment into one 0-100 number; here those KPIs come from the Site Audit's answers.
    """
    k = overview.get("kpis") or {}
    result = compute_score(
        ScoreInputs(
            ai_visibility=k.get("ai_visibility"),
            share_of_voice=k.get("share_of_voice"),
            citation_share=k.get("citation_share"),
            sentiment=k.get("sentiment"),
            naming_answers=int(k.get("naming_answers") or 0),
            competitors=run.competitors.count(),
        )
    )
    score, _ = RunScore.objects.update_or_create(
        analysis_run=run,
        defaults={key: result[key] for key in ("value", "version", "used", "left_out", "weights")},
    )
    return score


def _own_prompts(run: AnalysisRun) -> list[str]:
    """The prompts the user wrote or edited in onboarding (none: the audit writes its own)."""
    return [p.strip() for p in run.onboarding_prompts or [] if isinstance(p, str) and p.strip()]


def _previous_job(run: AnalysisRun) -> str:
    """The audit job of this brand's latest earlier completed run ("" if none or not recorded)."""
    earlier = (
        AnalysisRun.objects.filter(
            organization_id=run.organization_id,
            status=AnalysisRun.Status.COMPLETE,
            created_at__lt=run.created_at,
            site_audit__isnull=False,
        )
        .exclude(pk=run.pk)
        .order_by("-created_at")
        .first()
    )
    details = ((earlier.site_audit or {}).get("details") or {}) if earlier else {}
    return details.get("job_id") or ""


def run_site_audit_analysis(run_id: int) -> None:
    """The whole analysis for one run. Marks the run failed with the reason on any error."""
    run = AnalysisRun.objects.filter(pk=run_id).first()
    if run is None:
        logger.error("AnalysisRun %d not found", run_id)
        return
    AnalysisRun.objects.filter(pk=run_id).update(
        status=AnalysisRun.Status.CRAWLING, progress=START_PROGRESS, phase="Starting the site audit"
    )
    try:
        client = SiteAuditClient.from_settings()
        max_pages = plan_schedule.pages_for(_owner_email(run))
        job_id = client.start(
            run.url,
            max_pages=max_pages,
            prompts=plan_schedule.prompts_for(_owner_email(run)),
            custom_prompts=_own_prompts(run),
            previous_job=_previous_job(run),
            market=brand_setup.market(run.organization),
            competitors=brand_setup.competitors(run.organization),
        )
        snap = client.wait(job_id, on_progress=_on_progress(run_id), max_pages=max_pages)
        run.refresh_from_db()
        save_results(run, snap)
        logger.info("Site Audit analysis complete for run %d", run_id)
        geo_pillars.kickoff(run_id)
    except (SiteAuditError, OSError, ValueError, KeyError) as exc:
        # OSError covers requests' connection errors (they subclass it).
        logger.exception("Site Audit analysis failed for run %d: %s", run_id, exc)
        AnalysisRun.objects.filter(pk=run_id).update(
            status=AnalysisRun.Status.FAILED, error_message=f"Site audit failed: {exc}"[:2000]
        )
