"""The analysis pipeline entrypoints."""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed

from core.llm.client import get_collected_logs, start_log_collection

from ..models import (
    AIVisibilityProbe,
    AnalysisRun,
    BrandVisibility,
    Competitor,
    PageScore,
    PromptTrack,
    Recommendation,
)
from ..pipeline.aggregator import compute_composite, detect_industry
from ..pipeline.ai_visibility import score_ai_visibility
from ..pipeline.brand_naming import visibility_brand_label
from ..pipeline.brand_visibility import run_brand_visibility
from ..pipeline.competitors import discover_competitors
from ..pipeline.content import score_content
from ..pipeline.eeat import score_eeat
from ..pipeline.entity import score_entity
from ..pipeline.rec_aggregate import build_run_recommendations
from ..pipeline.recommendations import generate_recommendations
from ..pipeline.satisfaction import PageSignals
from ..pipeline.schema import score_schema
from ..pipeline.technical import score_technical
from ..services.geo_tasks import sync_geo_signal_tasks
from ..services.satisfaction_ledger import apply_gate
from ..services.task_enrichment import enrich_recommendations

# Imported as modules, not names: a bare `from .accounting import x`
# binds at import time and makes `patch.object(accounting, 'x')` a no-op.
from . import (
    accounting,  # noqa: F401
    competitive,  # noqa: F401
    crawling,  # noqa: F401
    progress,  # noqa: F401
)

logger = logging.getLogger("apps")


def _brand_runs(run: AnalysisRun):
    """Other analysis runs belonging to the same brand, or None when unknowable.

    Prefers the Organization and falls back to (email, url) for runs created
    before organizations existed. Outreach benchmarks are excluded outright:
    they are one-off prospect reports whose prompts must never join a customer's
    tracked set.
    """
    others = AnalysisRun.objects.exclude(pk=run.pk).exclude(run_type=AnalysisRun.RunType.OUTREACH)
    if run.organization_id:
        return others.filter(organization_id=run.organization_id)
    email = (run.email or "").strip().lower()
    if not email:
        return None
    return others.filter(email__iexact=email, url=run.url)


def _adopt_brand_prompts(run: AnalysisRun, limit: int) -> dict[str, "PromptTrack"]:
    """Move this brand's tracked prompts onto ``run``, keeping their identity.

    This is the whole fix, and it is deliberately a MOVE rather than a copy.

    A tracked prompt is a measurement series: its value is that the same
    question is asked run after run so visibility can be compared over time.
    The pipeline used to create a brand-new PromptTrack per run, which meant
    every re-analysis started a fresh series — the tracker showed ten different
    prompts, each with one run of results and therefore 0% and no trend.
    Carrying the *text* forward would have fixed the table and left the history
    just as broken, because the results still hung off a brand-new row.

    Re-pointing the existing rows at the new run keeps the primary key, the
    original created_at ("tracked since"), and every past PromptResult, so this
    run's answers append to the series instead of replacing it. It also keeps
    `run.prompt_tracks` working for the ~15 call sites that read prompts that
    way, and keeps prompt ids stable for the task→prompt deep links.

    Returns {normalized prompt text: PromptTrack} for the caller to reuse.
    """
    from ..models import PromptTrack

    previous = _brand_runs(run)
    if previous is None:
        return {}

    adopted: dict[str, PromptTrack] = {}
    for track in (
        PromptTrack.objects.filter(analysis_run__in=previous, deleted_at__isnull=True)
        .order_by("-created_at")
        .iterator()
    ):
        key = (track.prompt_text or "").strip().lower()
        # Newest-first, so a duplicate seen later is the older copy left behind
        # by the pre-fix behaviour. Skip it; only one row per question survives.
        if not key or key in adopted or len(adopted) >= limit:
            continue
        adopted[key] = track

    if adopted:
        PromptTrack.objects.filter(pk__in=[t.pk for t in adopted.values()]).update(analysis_run=run)
        logger.info("Run %d: adopted %d tracked prompt(s) with their history", run.id, len(adopted))
    return adopted


def _save_probes_and_tracks(
    run: AnalysisRun,
    probes_data: list[dict],
    brand_name: str,
    brand_url: str,
    crawl_text: str = "",
    meta_description: str = "",
    site_pages: list[str] | None = None,
    industry: str = "",
    country: str = "",
):
    """Save AIVisibilityProbe rows and generate AI-powered brand-specific prompt tracks."""
    from apps.accounts.subscription_utils import get_plan_limits, is_plan_limits_enforcement_enabled

    from ..pipeline.citations import competitor_hosts_for_run, host_of, persist_prompt_result
    from ..pipeline.prompt_tracker import (
        classify_prompt_intent_and_type,
        compute_prompt_score,
        fire_prompt_across_engines,
        generate_brand_prompts,
    )

    # Save visibility probes — one INSERT, not one per probe (no custom save()/signals).
    AIVisibilityProbe.objects.bulk_create(
        [AIVisibilityProbe(analysis_run=run, **probe) for probe in probes_data]
    )

    em = (run.email or "").strip().lower()
    limits = get_plan_limits(run.email)
    enforce = is_plan_limits_enforcement_enabled() and em
    allowed_engines = limits["engines"] if enforce else None
    max_prompts = min(10, limits["max_prompts"]) if enforce else 10

    stored = list(run.onboarding_prompts or []) if getattr(run, "onboarding_prompts", None) else []
    stored = [p.strip() for p in stored if isinstance(p, str) and p.strip()]

    # Adopt first, and unconditionally. The prompts a brand already tracks are
    # already theirs, so re-measuring them is never something the plan cap may
    # refuse — the cap governs how many NEW prompts may be created. The old code
    # counted every PromptTrack ever written for the email (soft-deleted rows
    # included, duplicates from each past run included) and subtracted that from
    # the allowance BEFORE deciding anything, so a user at their limit got
    # gen_count == 0 and an analysis that measured nothing at all.
    adopted = _adopt_brand_prompts(run, max_prompts)
    brand_prompts = [track.prompt_text for track in adopted.values()]

    # Only the shortfall is ever created new: a brand already tracking its full
    # allowance generates nothing, which is what makes the set stable forever.
    shortfall = max_prompts - len(brand_prompts)
    fresh: list[str] = []
    if shortfall > 0 and stored:
        fresh = stored
    elif shortfall > 0:
        try:
            from apps.organizations.services.brand_context import build_context
            from apps.organizations.services.retrieval import build_knowledge_block

            # Epic 4 (RAG): reason over retrieved, relevant knowledge instead of a raw
            # crawl-text slice. The knowledge base is populated late in a run, so the
            # brand's first analysis has an empty KB and cleanly falls back to crawl_text;
            # later runs retrieve real content. The brand card stays the system= prompt.
            kb_query = " ".join(filter(None, [brand_name, industry, "products, services, pricing, audience"]))
            page_content = build_knowledge_block(run, kb_query) or crawl_text

            fresh = generate_brand_prompts(
                brand_name=brand_name,
                brand_url=brand_url,
                industry=industry,
                page_content=page_content,
                meta_description=meta_description,
                products=site_pages,
                location="",
                country=country,
                count=shortfall,
                brand_card=build_context(run),
                cache_org=run.organization,
            )
        except Exception as exc:
            logger.warning("AI prompt generation failed for run %d: %s", run.id, exc)
            fresh = []

    # Never re-add a question this brand already tracks — that is how the same
    # prompt ended up on two rows with the history split between them.
    for text in fresh:
        cleaned = (text or "").strip()
        if not cleaned or cleaned.lower() in adopted or len(brand_prompts) >= max_prompts:
            continue
        adopted[cleaned.lower()] = None  # reserve the slot; row created below
        brand_prompts.append(cleaned)

    # Fire all prompts in parallel — each prompt hits 4 LLMs + Google + Bing
    # (independent of every other prompt), so a thread pool collapses what was
    # ~10 × per-prompt-latency down to roughly one prompt's worth of wall time.
    # max_workers=5 throttles concurrent provider load while still getting
    # most of the speedup; each worker internally fans out to all engines.
    brand_host = host_of(brand_url)
    rival_hosts = competitor_hosts_for_run(run)

    def _process_prompt(prompt_text: str):
        intent, prompt_type = classify_prompt_intent_and_type(
            prompt_text,
            brand_name,
            brand_url,
        )
        engine_results = fire_prompt_across_engines(
            prompt_text,
            brand_name,
            brand_url,
            runs=1,
            allowed_engines=allowed_engines,
        )
        return prompt_text, intent, prompt_type, engine_results

    processed: list[tuple[str, str, str, list[dict]]] = []
    if brand_prompts:
        # This loop is ~66% of the whole analysis: every prompt is asked of all
        # seven answer engines with web search. It used to sit on one checkpoint
        # for the entire duration, which is what made the bar look frozen.
        total_prompts = len(brand_prompts)
        with ThreadPoolExecutor(max_workers=5) as executor:
            futures = [executor.submit(_process_prompt, p) for p in brand_prompts]
            for done, future in enumerate(as_completed(futures), start=1):
                try:
                    processed.append(future.result())
                except Exception as exc:
                    logger.warning("Prompt processing failed for run %d: %s", run.id, exc)
                progress._update_sub_progress(
                    run, 25, 78, done, total_prompts, "Asking AI engines your tracked prompts"
                )

    # DB writes stay sequential — Django ORM isn't thread-safe across saves
    # on SQLite, and the writes themselves are fast (no LLM latency).
    for prompt_text, intent, prompt_type, engine_results in processed:
        try:
            # Reuse the adopted row so this run's answers APPEND to the prompt's
            # history rather than starting a new series. Creating a row here
            # unconditionally is what reset every prompt to 0% each run.
            track = adopted.get((prompt_text or "").strip().lower())
            if track is None:
                track = PromptTrack.objects.create(
                    analysis_run=run,
                    prompt_text=prompt_text,
                    is_custom=False,
                    intent=intent,
                    prompt_type=prompt_type,
                )
            elif (track.intent, track.prompt_type) != (intent, prompt_type):
                # Re-classified: the taxonomy rules improve over time.
                track.intent = intent
                track.prompt_type = prompt_type
                track.save(update_fields=["intent", "prompt_type"])
            for r in engine_results:
                persist_prompt_result(track, r, brand_host, rival_hosts)

            all_results = list(
                track.results.values(
                    "brand_mentioned",
                    "sentiment",
                    "rank_position",
                    "confidence",
                    "engine",
                )
            )
            score_data = compute_prompt_score(all_results)
            track.score = score_data["score"]
            track.authority_score = score_data["authority_score"]
            track.content_quality_score = score_data["content_quality_score"]
            track.structural_score = score_data["structural_score"]
            track.semantic_score = score_data["semantic_score"]
            track.third_party_score = score_data["third_party_score"]
            track.save(
                update_fields=[
                    "score",
                    "authority_score",
                    "content_quality_score",
                    "structural_score",
                    "semantic_score",
                    "third_party_score",
                ]
            )
        except Exception as exc:
            logger.warning("PromptTrack persist failed for run %d: %s", run.id, exc)

    _kickoff_prompt_volume(run.id)


def _kickoff_prompt_volume(run_id: int) -> None:
    """Queue the DataForSEO search-volume backfill for this run's prompts.

    Off the pipeline deliberately: it is a paid third-party call that nothing
    downstream reads, so it must not add latency to an analysis or fail one.
    """
    from core import queue

    try:
        if queue.is_eager():
            from apps.analyzer.services.prompt_volume import backfill_run_volumes

            backfill_run_volumes(run_id)
        else:
            queue.send(queue.PROMPT_VOLUME, run_id)
    except Exception as exc:
        logger.warning("Prompt volume kickoff failed for run %d: %s", run_id, exc)


def _run_technical_checks(run: AnalysisRun) -> None:
    """robots.txt AI crawlers + sitemap health; failed checks become On-site tickets."""
    from ..services import technical_checks as technical_checks_service

    technical_checks_service.run_for(run)


def _run_partial_analysis(run: AnalysisRun, crawl):
    """
    Run partial analysis when crawler fails to get HTML.
    Still checks: robots.txt, sitemap, llms.txt, HTTPS, load time.
    Also runs entity + AI visibility via LLM (don't need HTML).
    """
    logger.info("Run %d: crawl failed (%s), running partial analysis", run.id, crawl.error)
    start_log_collection()
    progress._start_trace(run)

    progress._update_status(
        run, AnalysisRun.Status.ANALYZING, 20, "Page content unavailable — checking what we can"
    )

    # Content, schema, eeat all need HTML — score 0 with explanation
    content_score, content_details = (
        0.0,
        {
            "checks": {"crawl_failed": True},
            "findings": [],
            "note": f"Page content could not be accessed: {crawl.error}",
        },
    )
    schema_score_val, schema_details = (
        0.0,
        {
            "checks": {"crawl_failed": True},
            "findings": [],
            "note": f"Schema markup could not be checked: {crawl.error}",
        },
    )
    eeat_score_val, eeat_details = (
        0.0,
        {
            "checks": {"crawl_failed": True},
            "findings": [],
            "note": f"E-E-A-T signals could not be analyzed: {crawl.error}",
        },
    )

    progress._update_status(
        run, AnalysisRun.Status.ANALYZING, 40, "Checking robots.txt, sitemap and llms.txt"
    )

    # Technical — works without HTML (robots.txt, sitemap, llms.txt, HTTPS)
    technical_score_val, technical_details = score_technical(crawl)

    # Run entity + AI visibility + brand visibility in parallel
    entity_score_val, entity_details = 0.0, {}
    ai_vis_score, ai_vis_details, probes_data = 0.0, {}, []
    brand_vis_result = None

    brand_name = visibility_brand_label(run.url, run.brand_name)
    if run.brand_name != brand_name:
        run.brand_name = brand_name
        run.save(update_fields=["brand_name"])

    def _run_entity():
        return score_entity(crawl)

    def _run_ai_vis():
        return score_ai_visibility(crawl, target_country=(run.country or "").strip() or None)

    def _run_brand_vis():
        return run_brand_visibility(brand_name, run.url)

    progress._update_status(run, AnalysisRun.Status.ANALYZING, 55, "Measuring AI visibility")

    with ThreadPoolExecutor(max_workers=3) as executor:
        entity_future = executor.submit(_run_entity)
        ai_vis_future = executor.submit(_run_ai_vis)
        brand_vis_future = executor.submit(_run_brand_vis)

        try:
            entity_score_val, entity_details = entity_future.result()
        except Exception as exc:
            logger.warning("Entity scoring failed for run %d: %s", run.id, exc)
            entity_details = {"error": str(exc)}

        try:
            ai_vis_score, ai_vis_details, probes_data = ai_vis_future.result()
        except Exception as exc:
            logger.warning("AI visibility failed for run %d: %s", run.id, exc)
            ai_vis_details = {"error": str(exc)}

        try:
            brand_vis_result = brand_vis_future.result()
        except Exception as exc:
            logger.warning("Brand visibility failed for run %d: %s", run.id, exc)

    progress._update_status(run, AnalysisRun.Status.ANALYZING, 80, "Building recommendations")

    _save_probes_and_tracks(
        run,
        probes_data,
        run.brand_name or run.url,
        run.url,
        crawl_text=crawl.text[:2000] if crawl.text else "",
    )

    progress._update_status(run, AnalysisRun.Status.SCORING, 85, "Calculating your GEO score")

    composite = compute_composite(
        content_score,
        schema_score_val,
        eeat_score_val,
        technical_score_val,
        entity_score_val,
        ai_vis_score,
    )

    PageScore.objects.create(
        analysis_run=run,
        url=run.url,
        content_score=content_score,
        content_details=content_details,
        schema_score=schema_score_val,
        schema_details=schema_details,
        eeat_score=eeat_score_val,
        eeat_details=eeat_details,
        technical_score=technical_score_val,
        technical_details=technical_details,
        entity_score=entity_score_val,
        entity_details=entity_details,
        ai_visibility_score=ai_vis_score,
        ai_visibility_details=ai_vis_details,
        composite_score=composite,
    )

    # Recommendations
    pillar_details = {
        "content": content_details,
        "schema": schema_details,
        "eeat": eeat_details,
        "technical": technical_details,
        "entity": entity_details,
        "ai_visibility": ai_vis_details,
    }
    technical_details.setdefault("findings", [])
    if crawl.status_code == 403:
        technical_details["findings"].append("crawl_blocked_403")
    elif "timed out" in crawl.error.lower():
        technical_details["findings"].append("crawl_timeout")

    recs = generate_recommendations(pillar_details)
    # one INSERT instead of one per recommendation (finding_code set upstream; no signals).
    Recommendation.objects.bulk_create([Recommendation(analysis_run=run, **rec) for rec in recs])
    _run_technical_checks(run)

    # Save brand visibility
    if brand_vis_result:
        BrandVisibility.objects.create(analysis_run=run, **brand_vis_result)

    # Finalize as complete (partial), not failed
    run.composite_score = composite
    run.status = AnalysisRun.Status.COMPLETE
    run.progress = 100
    run.error_message = f"Partial results: {crawl.error}. Content, schema, and E-E-A-T could not be analyzed."
    run.llm_logs = get_collected_logs()
    run.save()
    accounting._record_spend(run)
    accounting._log_run_cost(run.id, run.llm_logs)
    progress._end_trace(run.id)
    logger.info("Partial analysis complete for run %d: score %.1f", run.id, composite)


def run_single_page_analysis(run_id: int):
    """Full analysis pipeline for a single page."""
    try:
        run = AnalysisRun.objects.get(pk=run_id)
    except AnalysisRun.DoesNotExist:
        logger.error("AnalysisRun %d not found", run_id)
        return

    try:
        start_log_collection()
        progress._start_trace(run)

        # Phase 1: Crawl (public URL first, then API fallback)
        progress._update_status(run, AnalysisRun.Status.CRAWLING, 3, "Fetching your pages")

        # Check if store has a storefront password (Shopify dev stores)
        storefront_password = ""
        if run.organization:
            from apps.integrations.models import Integration

            try:
                integration = Integration.objects.filter(
                    organization=run.organization,
                    is_active=True,
                    provider__in=["shopify", "wordpress"],
                ).first()
                if integration:
                    storefront_password = integration.metadata.get("storefront_password", "")
            except Exception:
                pass

        if not storefront_password:
            storefront_password = run.storefront_password or ""

        from ..pipeline.crawler import SiteMap, crawl_site

        # Prefer the @signalor/nextjs snapshot when available — it serves the
        # site's own rendered HTML from its deployment origin, bypassing
        # Cloudflare/Turnstile that would block a live crawl. Falls through to
        # the normal crawl when the SDK isn't installed or the pull fails.
        snapshot = crawling._crawl_via_nextjs_snapshot(run)
        if snapshot is not None:
            crawl, additional_crawls = snapshot
            site_map = SiteMap(homepage=run.url, pages=[c.url for c in additional_crawls])
        else:
            homepage_crawl, site_map, additional_crawls = crawl_site(
                run.url,
                storefront_password=storefront_password,
                max_pages=12,
            )
            crawl = homepage_crawl  # Primary crawl for backward compatibility

        if not crawl.ok:
            # Try fetching via connected integration (handles password-protected stores)
            api_crawl = crawling._crawl_via_integration(run)
            if api_crawl and api_crawl.ok:
                crawl = api_crawl
            else:
                # Check if this is a hard failure (no point in partial analysis)
                err = crawl.error or ""
                is_hard_fail = any(
                    kw in err.lower()
                    for kw in [
                        "password-protected",
                        "domain not found",
                        "ssl certificate",
                        "connection refused",
                        "not found (404)",
                        "permanently removed",
                    ]
                )
                if is_hard_fail:
                    run.status = AnalysisRun.Status.FAILED
                    run.error_message = crawl.error
                    run.save(update_fields=["status", "error_message"])
                    logger.warning("Run %d hard failed: %s", run.id, crawl.error)
                    return
                # Soft failure — run partial analysis
                _run_partial_analysis(run, crawl)
                return

        progress._update_status(run, AnalysisRun.Status.ANALYZING, 8, "Reading page content and structure")

        # Content hashing for change detection
        import hashlib

        content_hash = hashlib.sha256((crawl.text or "").encode()).hexdigest()
        run.content_hash = content_hash
        run.save(update_fields=["content_hash"])

        # Check if content changed since last run
        prev_run = (
            AnalysisRun.objects.filter(url=run.url, status="complete")
            .exclude(pk=run.pk)
            .order_by("-created_at")
            .first()
        )

        if prev_run and prev_run.content_hash == content_hash:
            # Content unchanged — reuse previous scores for static pillars
            prev_page = prev_run.page_scores.filter(url=run.url).first()
            if prev_page:
                logger.info(
                    "Run %d: content unchanged (hash=%s), reusing static scores from run %d",
                    run_id,
                    content_hash[:12],
                    prev_run.pk,
                )

        # Detect industry for adaptive weights
        industry = detect_industry(crawl.soup, crawl.text)
        logger.info("Run %d: detected industry = %s", run_id, industry)

        # Optional SiteOne technical/SEO enrichment (gated by SIGNALOR_USE_SITEONE;
        # best-effort — a failure never blocks the analysis).
        from ..pipeline import siteone_crawl

        siteone_report = None
        if siteone_crawl.is_configured():
            try:
                siteone_report = siteone_crawl.run_report(run.url, max_urls=12)
            except siteone_crawl.SiteOneError as exc:
                logger.warning("SiteOne report skipped for %s: %s", run.url, exc)

        # Phase 2: Run static pillars across ALL crawled pages
        # Score homepage first
        content_score, content_details = score_content(crawl, siteone=siteone_report)
        schema_score_val, schema_details = score_schema(crawl)
        technical_score_val, technical_details = score_technical(crawl, siteone=siteone_report)
        if siteone_report is None:
            # SiteOne off (as in production): build the same report shape from the
            # pages already crawled, for the Site errors card. Attached after scoring
            # on purpose, so it changes no score or recommendation.
            from ..pipeline.site_report import site_report

            own_report = site_report(crawl, list(additional_crawls))
            if own_report is not None:
                technical_details.setdefault("checks", {})["siteone"] = own_report

        # Score additional pages and aggregate
        all_content_scores = [content_score]
        all_schema_scores = [schema_score_val]
        page_scores_data = []

        for extra_crawl in additional_crawls:
            if not extra_crawl.ok:
                continue
            try:
                c_score, c_details = score_content(extra_crawl)
                s_score, s_details = score_schema(extra_crawl)
                all_content_scores.append(c_score)
                all_schema_scores.append(s_score)
                page_scores_data.append(
                    {
                        "url": extra_crawl.url,
                        "content_score": c_score,
                        "schema_score": s_score,
                        "content_details": c_details,
                        "schema_details": s_details,
                    }
                )
            except Exception as exc:
                logger.warning("Scoring failed for %s: %s", extra_crawl.url, exc)

        # Aggregate: use weighted average (homepage 40%, rest split 60%)
        if len(all_content_scores) > 1:
            other_content_avg = sum(all_content_scores[1:]) / len(all_content_scores[1:])
            content_score = all_content_scores[0] * 0.4 + other_content_avg * 0.6
            content_details["site_pages_scored"] = len(all_content_scores)
            content_details["homepage_score"] = all_content_scores[0]
            content_details["pages_avg_score"] = round(other_content_avg, 1)

        if len(all_schema_scores) > 1:
            other_schema_avg = sum(all_schema_scores[1:]) / len(all_schema_scores[1:])
            schema_score_val = all_schema_scores[0] * 0.4 + other_schema_avg * 0.6
            schema_details["site_pages_scored"] = len(all_schema_scores)

        # Store discovery info
        content_details["site_discovery"] = {
            "products": len(site_map.products),
            "collections": len(site_map.collections),
            "pages": len(site_map.pages),
            "blog_posts": len(site_map.blog_posts),
            "total_discovered": site_map.total,
            "pages_crawled": 1 + len(additional_crawls),
        }

        progress._update_status(run, AnalysisRun.Status.ANALYZING, 14, "Scoring content, schema and E-E-A-T")

        # Derive brand label from URL (corrects generic / mismatched stored names)
        brand_name = visibility_brand_label(run.url, run.brand_name)
        if run.brand_name != brand_name:
            run.brand_name = brand_name
            run.save(update_fields=["brand_name"])

        # Phase 3: Run LLM-dependent pillars + brand visibility IN PARALLEL
        eeat_score_val, eeat_details = 0.0, {}
        entity_score_val, entity_details = 0.0, {}
        ai_vis_score, ai_vis_details, probes_data = 0.0, {}, []
        brand_vis_result = None

        def _run_eeat():
            # Score E-E-A-T on homepage + aggregate with additional pages
            main_score, main_details = score_eeat(crawl)
            if additional_crawls:
                extra_scores = []
                for ec in additional_crawls:
                    if ec.ok:
                        try:
                            es, _ = score_eeat(ec, skip_gemini=True)
                            extra_scores.append(es)
                        except Exception:
                            pass
                if extra_scores:
                    extra_avg = sum(extra_scores) / len(extra_scores)
                    main_score = main_score * 0.4 + extra_avg * 0.6
                    main_details["site_pages_scored"] = 1 + len(extra_scores)
            return main_score, main_details

        def _run_entity():
            return score_entity(crawl, industry=industry, override_brand=brand_name)

        def _run_ai_vis():
            return score_ai_visibility(
                crawl, target_country=(run.country or "").strip() or None, override_brand=brand_name
            )

        def _run_brand_vis():
            return run_brand_visibility(brand_name, run.url)

        with ThreadPoolExecutor(max_workers=4) as executor:
            eeat_future = executor.submit(_run_eeat)
            entity_future = executor.submit(_run_entity)
            ai_vis_future = executor.submit(_run_ai_vis)
            brand_vis_future = executor.submit(_run_brand_vis)

            try:
                eeat_score_val, eeat_details = eeat_future.result()
            except Exception as exc:
                logger.warning("E-E-A-T scoring failed for run %d: %s", run_id, exc)
                eeat_details = {"error": str(exc)}

            progress._update_status(
                run, AnalysisRun.Status.ANALYZING, 18, "Checking how AI engines describe your brand"
            )

            try:
                entity_score_val, entity_details = entity_future.result()
            except Exception as exc:
                logger.warning("Entity scoring failed for run %d: %s", run_id, exc)
                entity_details = {"error": str(exc)}

            progress._update_status(run, AnalysisRun.Status.ANALYZING, 22, "Measuring AI visibility")

            try:
                ai_vis_score, ai_vis_details, probes_data = ai_vis_future.result()
            except Exception as exc:
                logger.warning("AI visibility failed for run %d: %s", run_id, exc)
                ai_vis_details = {"error": str(exc)}

            try:
                brand_vis_result = brand_vis_future.result()
            except Exception as exc:
                logger.warning("Brand visibility failed for run %d: %s", run_id, exc)

        progress._update_status(run, AnalysisRun.Status.ANALYZING, 25, "Writing prompts to track")

        # Save AI probes + backfill prompt tracking with full brand context
        # Extract meta description for prompt generation
        _meta_desc = ""
        if crawl.soup:
            _md = crawl.soup.find("meta", attrs={"name": "description"})
            _meta_desc = _md["content"].strip() if _md and _md.get("content") else ""

        # Get page titles from discovered site pages
        _site_page_titles = []
        for ec in additional_crawls:
            if ec.ok and ec.soup:
                t = ec.soup.find("title")
                if t and t.get_text(strip=True):
                    _site_page_titles.append(t.get_text(strip=True))

        _save_probes_and_tracks(
            run,
            probes_data,
            run.brand_name or run.url,
            run.url,
            crawl_text=crawl.text[:2000],
            meta_description=_meta_desc,
            site_pages=_site_page_titles or None,
            industry=industry,
            country=(run.country or "").strip(),
        )

        # Phase 4: Scoring with smoothing
        progress._update_status(run, AnalysisRun.Status.SCORING, 80, "Calculating your GEO score")

        # Score smoothing: blend LLM-dependent pillars with previous run
        # Static pillars (content, schema, technical) are NOT smoothed — they reflect current state
        # LLM pillars (eeat, entity, ai_visibility) are smoothed to reduce noise
        prev_page = (
            PageScore.objects.filter(url=run.url, analysis_run__status="complete")
            .exclude(analysis_run=run)
            .order_by("-created_at")
            .first()
        )

        SMOOTH_ALPHA = 0.4  # weight for NEW score
        if prev_page:
            raw_eeat = eeat_score_val
            raw_entity = entity_score_val
            raw_ai_vis = ai_vis_score

            eeat_score_val = prev_page.eeat_score * (1 - SMOOTH_ALPHA) + eeat_score_val * SMOOTH_ALPHA
            entity_score_val = prev_page.entity_score * (1 - SMOOTH_ALPHA) + entity_score_val * SMOOTH_ALPHA
            ai_vis_score = prev_page.ai_visibility_score * (1 - SMOOTH_ALPHA) + ai_vis_score * SMOOTH_ALPHA

            logger.info(
                "Run %d: smoothed scores - E-E-A-T: %.1f->%.1f, Entity: %.1f->%.1f, AI Vis: %.1f->%.1f",
                run_id,
                raw_eeat,
                eeat_score_val,
                raw_entity,
                entity_score_val,
                raw_ai_vis,
                ai_vis_score,
            )

            # Store raw scores for transparency
            eeat_details["raw_score"] = raw_eeat
            eeat_details["smoothed_from_run"] = prev_page.analysis_run_id
            entity_details["raw_score"] = raw_entity
            ai_vis_details["raw_score"] = raw_ai_vis

        composite = compute_composite(
            content_score,
            schema_score_val,
            eeat_score_val,
            technical_score_val,
            entity_score_val,
            ai_vis_score,
            industry=industry,
        )

        PageScore.objects.create(
            analysis_run=run,
            url=run.url,
            content_score=content_score,
            content_details=content_details,
            schema_score=schema_score_val,
            schema_details=schema_details,
            eeat_score=eeat_score_val,
            eeat_details=eeat_details,
            technical_score=technical_score_val,
            technical_details=technical_details,
            entity_score=entity_score_val,
            entity_details=entity_details,
            ai_visibility_score=ai_vis_score,
            ai_visibility_details=ai_vis_details,
            composite_score=composite,
            content_hash=content_hash,
        )

        # Save per-page scores for additional crawled pages
        for pd in page_scores_data:
            try:
                PageScore.objects.create(
                    analysis_run=run,
                    url=pd["url"],
                    content_score=pd["content_score"],
                    content_details=pd["content_details"],
                    schema_score=pd["schema_score"],
                    schema_details=pd["schema_details"],
                    eeat_score=0,
                    eeat_details={},
                    technical_score=0,
                    technical_details={},
                    entity_score=0,
                    entity_details={},
                    ai_visibility_score=0,
                    ai_visibility_details={},
                    composite_score=0,
                )
            except Exception:
                pass

        # Phase 5: Recommendations
        pillar_details = {
            "content": content_details,
            "schema": schema_details,
            "eeat": eeat_details,
            "technical": technical_details,
            "entity": entity_details,
            "ai_visibility": ai_vis_details,
        }
        pillar_scores = {
            "content": content_score,
            "schema": schema_score_val,
            "eeat": eeat_score_val,
            "technical": technical_score_val,
            "entity": entity_score_val,
            "ai_visibility": ai_vis_score,
        }
        # Fold in SiteOne technical-crawl findings as tasks (otherwise display-only).
        extra_recs = siteone_crawl.to_recommendations(siteone_report) if siteone_report is not None else []
        # Shared orchestrator: runs the engine over the homepage + every additional
        # page, grounds each task in real evidence, dedupes across pages, and caps.
        recs = build_run_recommendations(
            pillar_details,
            page_scores_data,
            pillar_scores,
            industry=industry,
            run_url=run.url,
            extra_recs=extra_recs,
        )
        # AI crawler access. Highest-severity finding the product can make: a
        # blocked crawler caps every other effort at zero, and Cloudflare ships
        # its AI-crawler block on by default, so sites block every engine without
        # anyone having chosen to. Fail-soft — never gates the run.
        try:
            from ..services.crawler_access import build_report, to_recommendations

            _access = build_report(
                run.organization,
                robots_txt=crawling._robots_txt_for(crawl),
                known_urls=[p["url"] for p in page_scores_data] or [crawl.url],
            )
            _access_recs = to_recommendations(_access)
            if _access_recs:
                recs.extend(_access_recs)
                logger.info(
                    "Run %d: %d AI-crawler access finding(s); blocked=%s",
                    run_id,
                    len(_access_recs),
                    _access.summary()["blocked_engines"],
                )
        except Exception:
            logger.exception("Run %d: crawler access check failed", run_id)

        # Open-ended site audit: findings the 83 fixed rules cannot express,
        # read off the crawled pages plus every signal we already have for this
        # run (analyzer checks, SiteOne, GA4/GSC, AI visibility). Additive and
        # fail-soft — the rule engine's output stands on its own if this fails.
        try:
            from ..pipeline.site_findings import discover_site_findings
            from ..services.overview_signals import build_overview_signals
            from ..services.task_signals import collect_all

            try:
                _signals = build_overview_signals(run)
            except Exception:
                logger.exception("Run %d: overview signals unavailable for site findings", run_id)
                _signals = None

            # Everything else the run already measured: which prompts were lost and
            # who was cited instead, real crawler telemetry, prompt-to-page
            # coverage, competitors, citation gaps, authority, brand profile.
            # Each collector is independently fail-soft, so a missing source costs
            # one section of grounding rather than the whole discovery pass.
            _run_signals = collect_all(run)
            logger.info(
                "Run %d: task signals available: %s",
                run_id,
                ", ".join(sorted(k for k, v in _run_signals.items() if v)) or "none",
            )

            _discovered = discover_site_findings(
                [crawl, *additional_crawls],
                brand=run.brand_name or "",
                homepage_url=run.url,
                existing_recs=recs,
                pillar_details=pillar_details,
                siteone=(
                    siteone_crawl.to_check_payload(siteone_report) if siteone_report is not None else None
                ),
                signals=_signals,
                ai_visibility=ai_vis_details,
                run_signals=_run_signals,
            )
            if _discovered:
                recs.extend(_discovered)
                logger.info("Run %d: added %d site-specific findings", run_id, len(_discovered))
        except Exception:
            logger.exception("Run %d: site finding discovery failed", run_id)

        # Satisfaction gate: drop any task a multi-signal check proves is already
        # done on every affected page, so "already-fixed" items never surface.
        # Suppress-only + runs on the crawl already in memory (no extra fetch).
        try:
            page_signals = {}
            for _c in [crawl, *additional_crawls]:
                _ps = PageSignals.from_crawl(_c)
                if _ps is not None:
                    page_signals[_ps.url] = _ps
            recs, _suppressed = apply_gate(run, recs, page_signals)
            if _suppressed:
                logger.info(
                    "Run %d: satisfaction gate suppressed %d already-done task(s): %s",
                    run_id,
                    len(_suppressed),
                    sorted({r.get("finding_code") for r in _suppressed}),
                )
        except Exception:
            logger.exception("Run %d: satisfaction gate failed", run_id)
        # Draft concrete, page-specific fix content for the top-ranked tasks
        # (best-effort; leaves the static action as fallback on any failure).
        try:
            # Cap lives in the service (TASK_ENRICH_TOP_N) so it is tunable
            # without a code change; passing it here would silently override that.
            enrich_recommendations(run, recs)
        except Exception:
            logger.exception("Run %d: task enrichment failed", run_id)
        # one INSERT instead of one per recommendation (see note above).
        Recommendation.objects.bulk_create([Recommendation(analysis_run=run, **rec) for rec in recs])
        _run_technical_checks(run)

        # GEO-signal tasks from measured prompt/citation/competitor gaps. Prompts
        # already fired in _save_probes_and_tracks above, so results are available.
        # Best-effort: empty (returns 0) when no prompt data; never blocks the run.
        try:
            n_geo = sync_geo_signal_tasks(run, industry=industry)
            if n_geo:
                logger.info("Run %d: added %d GEO-signal tasks", run_id, n_geo)
        except Exception:
            logger.exception("Run %d: GEO-signal task generation failed", run_id)

        # Save brand visibility
        if brand_vis_result:
            BrandVisibility.objects.create(analysis_run=run, **brand_vis_result)

        # Phase 6: Competitor discovery & scoring (static-only, no LLM for competitors)
        progress._update_status(run, AnalysisRun.Status.SCORING, 84, "Finding competitors AI engines cite")
        try:
            competitor_list = discover_competitors(crawl, user_country=(run.country or "").strip() or None)

            # Score competitors in parallel (static-only, no LLM)
            def _score_comp(comp_data):
                page_data, comp_composite = competitive._score_competitor_static(comp_data["url"])
                return comp_data, page_data, comp_composite

            # Each competitor is a full fetch and score of someone else's site,
            # so this is the second place the bar used to freeze.
            total_comps = len(competitor_list)
            with ThreadPoolExecutor(max_workers=4) as executor:
                futures = [executor.submit(_score_comp, cd) for cd in competitor_list]
                for comps_done, future in enumerate(as_completed(futures), start=1):
                    progress._update_sub_progress(
                        run, 84, 94, comps_done, total_comps, "Scoring competitor sites"
                    )
                    try:
                        comp_data, page_data, comp_composite = future.result()
                        comp = Competitor.objects.create(
                            analysis_run=run,
                            name=comp_data["name"],
                            url=comp_data["url"],
                            industry=comp_data.get("industry", ""),
                            tier=comp_data.get("tier", ""),
                            target_market=comp_data.get("target_market", ""),
                            geography=comp_data.get("geography", ""),
                            pricing_model=comp_data.get("pricing_model", ""),
                            estimated_revenue_band=comp_data.get("estimated_revenue_band", ""),
                            positioning=comp_data.get("positioning", ""),
                            relevance_score=comp_data.get("relevance_score"),
                        )
                        if page_data:
                            comp_page = PageScore.objects.create(analysis_run=run, **page_data)
                            comp.page_score = comp_page
                            comp.composite_score = comp_composite
                            comp.scored = True
                            comp.save()
                    except Exception as exc:
                        logger.warning("Competitor scoring failed: %s", exc)
        except Exception as exc:
            logger.warning("Competitor discovery failed for run %d: %s", run_id, exc)

        # Top up with rivals the AI engines cite in this run's answers, so a thin or
        # failing search no longer leaves the brand with zero competitors.
        try:
            from ..pipeline.competitors_from_answers import add_from_answers, brand_about

            add_from_answers(run, run.brand_name or "", brand_about(crawl))
        except Exception as exc:
            logger.warning("Competitors from AI answers failed for run %d: %s", run_id, exc)

        # Competitors are discovered AFTER the prompts fired, so their citations
        # were persisted with is_competitor=False (empty host set at the time).
        # Back-fill the flag now that we know the competitor hosts.
        try:
            from ..pipeline.citations import reclassify_competitor_citations

            reclassify_competitor_citations(run)
        except Exception as exc:
            logger.warning("Competitor citation reclassify failed for run %d: %s", run_id, exc)

        # Epic 2: bootstrap a PENDING BrandProfile from this run's signals (BrandKit +
        # competitors + run fields) so it can be reviewed/approved. Fail-soft — the
        # bootstrap never raises, and an org-less run simply produces nothing.
        try:
            from apps.organizations.services.brand_profile import bootstrap_from_run

            bootstrap_from_run(run, market_profile={})
        except Exception as exc:
            logger.warning("Brand profile bootstrap failed for run %d: %s", run_id, exc)

        # Epic 3: ingest every page we already crawled (homepage + extras) into the
        # org knowledge base. Fail-soft and org-scoped — anonymous runs are skipped
        # inside the service, and ingestion never gates the run's completion.
        from django.conf import settings as _settings

        if getattr(_settings, "SIGNALOR_ENABLE_INGESTION", True):
            try:
                from apps.organizations.services.corpus_ingest import ingest_run_pages

                pages = [{"url": crawl.url, "html": crawl.html, "text": crawl.text}]
                pages += [{"url": c.url, "html": c.html, "text": c.text} for c in additional_crawls if c.ok]
                ingest_run_pages(run, pages)
            except Exception as exc:
                logger.warning("Corpus ingestion failed for run %d: %s", run_id, exc)

        # Finalize
        run.composite_score = composite
        run.status = AnalysisRun.Status.COMPLETE
        run.progress = 100
        # Clear any stale error (e.g. a "stalled" message the watchdog set while
        # this run was waiting in the queue) — it completed cleanly after all.
        run.error_message = ""
        run.save()
        logger.info("Analysis complete for run %d: score %.1f", run_id, composite)
        # Meter this run *before* dispatching more billable work. The budget gate
        # inside reads llm_cost_usd back from the database, and until this call
        # lands the just-completed run still reads as $0 there - so an account
        # sitting just under its cap looked clear and fired 40 more calls.
        accounting._record_run_spend(run, run_id)
        # Competitive prompts are NOT fired here any more. Firing them on every
        # completed run cost ~$0.75 - 39% of the whole analysis - whether or not
        # anyone ever opened the page that displays them. They are now generated
        # on first view (see CompetitorPromptListView), which produces the same
        # rows for anyone who looks and nothing for everyone who does not.

    except Exception as exc:
        logger.error("Analysis failed for run %d: %s", run_id, exc, exc_info=True)
        run.status = AnalysisRun.Status.FAILED
        run.error_message = str(exc)
        run.save()
    finally:
        accounting._finalize_accounting(run, run_id)


def _kickoff_sitemap_audit(run_id: int) -> None:
    """Create a SitemapAudit row and dispatch the crawl to a Celery worker.

    Called from start_analysis_task so the sitemap crawl runs in PARALLEL
    with the main page analysis — the Sitemap tab shows progress immediately
    instead of staying on the "Run audit" empty state until the main run
    finishes. Failures here are non-fatal: the main analysis is independent.

    When CELERY_BROKER_URL is unset (local dev), the task runs eagerly
    in-process via CELERY_TASK_ALWAYS_EAGER.
    """
    try:
        from core import queue

        from ..models import SitemapAudit
        from ..pipeline.sitemap_audit import HARD_URL_CAP

        run = AnalysisRun.objects.get(pk=run_id)
        audit = SitemapAudit.objects.create(
            analysis_run=run,
            status=SitemapAudit.Status.QUEUED,
            crawl_limit=HARD_URL_CAP,
        )
        queue.send(queue.SITEMAP_AUDIT, audit.id, broker="default")
    except Exception as exc:
        logger.warning("Auto sitemap audit kickoff failed for run %d: %s", run_id, exc)


def start_analysis_task(run_id: int):
    """Dispatch the main analysis and fire the sitemap audit in parallel so the
    Sitemap tab is populated as soon as possible.

    The main analysis goes onto the RabbitMQ queue (``analyzer.run_analysis``)
    when a broker is configured, so it runs on a dedicated worker off the web
    process. When no broker is set (local dev / tests) the RabbitMQ app is in
    eager mode, which would block the HTTP response for the whole run — so we
    fall back to the original daemon thread to keep ``/analyze/`` fast.
    """
    run = AnalysisRun.objects.filter(pk=run_id).only("id", "email").first()
    if run is None:
        return

    # Budget fuse. An analysis costs real money, so an account that has burned
    # through its plan's LLM allowance must not keep queueing more. Fails open
    # (see services/llm_spend) — a broken meter should not stop paying customers.
    status = accounting._budget_status(run.email)
    if status is not None and not status.allowed:
        logger.warning(
            "Run %d blocked: %s has spent $%.2f of its $%.2f LLM allowance in the last 30 days",
            run_id,
            status.email or "(anonymous)",
            status.spent_usd,
            status.limit_usd,
        )
        AnalysisRun.objects.filter(pk=run_id).update(
            status=AnalysisRun.Status.FAILED,
            error_message=(
                "This account has reached its monthly AI usage allowance. "
                "It resets on a rolling 30-day basis, or upgrade for a higher limit."
            ),
        )
        return

    from core import queue

    if queue.is_eager():
        threading.Thread(target=run_single_page_analysis, args=(run_id,), daemon=True).start()
    else:
        queue.send(queue.ANALYSIS_RUN, run_id)

    # Sibling sitemap audit — runs concurrently with the main analysis above.
    # Dispatch in its own thread: with no Celery broker (local dev) .delay()
    # runs EAGERLY in-process, so calling it inline would block the HTTP
    # response for the full sitemap crawl and trip the frontend's request
    # timeout. A thread keeps /analyze/ fast in both eager and brokered modes.
    threading.Thread(target=_kickoff_sitemap_audit, args=(run_id,), daemon=True).start()
