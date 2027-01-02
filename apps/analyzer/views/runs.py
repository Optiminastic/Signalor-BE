"""The analysis run lifecycle: start, read, list, export, schedule."""

from django.http import HttpResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.accounts import result_preview
from apps.accounts.subscription_utils import (
    analysis_allowed_for_email,
    analysis_count_limit_reached,
    plan_limit_error_response_dict,
    project_limit_reached,
    prompt_batch_would_exceed,
)
from apps.organizations.models import Organization
from core.permissions.middleware import _client_ip
from core.permissions.throttling import (
    AuthSendThrottle,
    ExpensiveThrottle,
    PollingThrottle,
)

from ..free_analysis import free_analysis_block
from ..models import (
    AnalysisRun,
    Recommendation,
)
from ..onboarding_security import (
    gate_onboarding_endpoint as _gate_onboarding_endpoint,
)
from ..onboarding_security import (
    mint_token as _mint_onboarding_token,
)
from ..onboarding_security import (
    turnstile_enabled as _turnstile_enabled,
)
from ..onboarding_security import (
    verify_turnstile as _verify_turnstile,
)
from ..serializers import (
    AnalysisRunDetailSerializer,
    AnalysisRunListSerializer,
    StartAnalysisSerializer,
)
from ..site_audit import brand_setup, live_jobs
from ..tasks import start_analysis_task
from ._shared import (
    logger,
)


class OnboardingStartView(APIView):
    """
    POST /api/analyzer/onboarding-start/

    Mints a short-lived signed token (~15 min) that downstream public AI
    endpoints (currently /generate-prompts/) require in the
    ``X-Onboarding-Token`` header.

    Body (optional):
      { "turnstile_token": "<cf turnstile response>" }  # accepted, not verified

    **Turnstile is currently disabled.** ``onboarding_security.turnstile_enabled``
    returns False unconditionally - the Cloudflare check was removed - so
    ``turnstile_token`` is accepted and ignored, and ``turnstile_enabled`` in the
    response is always False. Setting ``TURNSTILE_SECRET`` does *not* re-enable
    it; that function has to change first. The docstring previously claimed the
    opposite, which read as bot protection that is not actually running.

    What does defend this endpoint today: the global IP middleware plus this
    throttle. That still breaks rotating-IP wallet-drain on /generate-prompts,
    because each fresh IP must round-trip here first (heavily throttled) - but
    it is IP-based only, with no proof-of-humanity.
    """

    permission_classes = [AllowAny]
    throttle_classes = [AuthSendThrottle]

    def post(self, request):
        client_ip = _client_ip(request)
        turnstile_token = (request.data.get("turnstile_token") or "").strip()
        if _turnstile_enabled():
            ok, reason = _verify_turnstile(turnstile_token, client_ip)
            if not ok:
                logger.warning("onboarding_start turnstile fail ip=%s reason=%s", client_ip, reason)
                return Response(
                    {"detail": "Bot check failed. Refresh and try again.", "reason": reason},
                    status=status.HTTP_403_FORBIDDEN,
                )
        token = _mint_onboarding_token(client_ip)
        return Response(
            {
                "token": token,
                "expires_in": 900,
                "turnstile_enabled": _turnstile_enabled(),
            }
        )


class StartAnalysisView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request):
        serializer = StartAnalysisSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)

        data = dict(serializer.validated_data)
        verify_workspace = data.pop("verify_org_workspace", False)
        cleaned_prompts = data.pop("_cleaned_prompts", None)
        if cleaned_prompts is None:
            cleaned_prompts = []
        data.pop("prompts", None)

        email = data.get("email", "")
        org_id = data.get("org_id")

        # Onboarding gate: anon / free callers must hold a token minted by
        # /onboarding-start/ (which is Turnstile-gated). Active subscribers
        # bypass — the dashboard "run new analysis" button has no Turnstile.
        ok, reason = _gate_onboarding_endpoint(request, email)
        if not ok:
            logger.info("start_analysis token_reject ip=%s reason=%s", _client_ip(request), reason)
            return Response(
                {
                    "detail": "Onboarding token required. POST /api/analyzer/onboarding-start/ first.",
                    "reason": reason,
                },
                status=status.HTTP_401_UNAUTHORIZED,
            )

        # An ``org_id`` the caller does not own was accepted verbatim below: the run
        # was created under that org (cross-tenant write), the project cap was
        # skipped because it only fires when org_id is absent, and an in-flight run
        # in that org came back with its ``slug`` in the response. Anonymous scans
        # (no org_id) are still allowed — that is the onboarding flow.
        if org_id:
            from ..access import resolve_scoped_org

            # write=True: starting a run bills the brand's owner and rewrites its
            # reports, so an agency Member with read access must not trigger one.
            _org, org_err = resolve_scoped_org(email, org_id, write=True)
            if org_err:
                return org_err

        # Subscription gate applies to ACCOUNT-scoped runs only. Anonymous
        # submissions (no email) are the free audit tool — "no sign-up required"
        # is the product promise — and their abuse gate is the onboarding token
        # above (single-use, minted via a heavily throttled endpoint), plus the
        # per-IP ExpensiveThrottle on this view. With SUBSCRIPTION_REQUIRED=true
        # an unconditional check here 403'd every free-tool scan with
        # "Email is required", which the tool cannot ever satisfy.
        is_free_run = False
        if email:
            allowed, sub_err = analysis_allowed_for_email(email, data["url"])
            if not allowed:
                # An unpaid account still gets its one free analysis.
                sub_err = free_analysis_block(email, data["url"])
                if sub_err:
                    return Response({"error": sub_err}, status=status.HTTP_403_FORBIDDEN)
                is_free_run = True

        # Project cap: if the caller is at their plan's project limit AND this
        # analysis would land in a fresh org (no existing org for this email),
        # block it. Without this, free-tier users could create unlimited
        # orphan AnalysisRuns and burn AI calls without ever creating an org.
        if email and not org_id:
            existing_org = Organization.objects.filter(owner_email=email).first()
            if not existing_org:
                reached, msg = project_limit_reached(email)
                if reached:
                    return Response(
                        plan_limit_error_response_dict(msg),
                        status=status.HTTP_403_FORBIDDEN,
                    )

        # Plan cap: each completed analysis adds up to 10 prompt tracks.
        # Anonymous (no email) requests are free-tool scans — no account to cap.
        if email:
            brands = Organization.objects.filter(owner_email=email)
            brand = brands.filter(pk=org_id).first() if org_id else brands.first()
            batch_exceeds, batch_msg = prompt_batch_would_exceed(email, 10, brand)
            if batch_exceeds:
                return Response(
                    plan_limit_error_response_dict(batch_msg),
                    status=status.HTTP_403_FORBIDDEN,
                )

        # One analysis at a time per brand: if this org already has a run in
        # flight (on ANY url), return it instead of starting a second. Falls back
        # to the per-(email, url) check for anonymous / no-org submissions.
        from ..run_guard import IN_FLIGHT_STATUSES, active_run_for

        submitted_url = data["url"]
        if org_id:
            existing = active_run_for(Organization.objects.filter(pk=org_id).first())
        elif email:
            existing = AnalysisRun.objects.filter(
                email=email,
                url=submitted_url,
                status__in=IN_FLIGHT_STATUSES,
            ).first()
        else:
            existing = None

        if existing:
            same_url = existing.url == submitted_url
            return Response(
                {
                    "id": existing.id,
                    "slug": existing.slug,
                    "url": existing.url,
                    "status": existing.status,
                    "message": (
                        "Analysis already in progress for this URL"
                        if same_url
                        else "An analysis is already running for this brand. Only one runs at a time."
                    ),
                },
                status=status.HTTP_200_OK,
            )

        # Resolve organization
        org = None
        if org_id:
            org = Organization.objects.filter(pk=org_id).first()
        elif email:
            org = Organization.objects.filter(owner_email=email).first()

        # 24h cooldown: one completed analysis per brand per day. A cheap gate on
        # top of the in-flight guard above — re-running unchanged data just burns
        # LLM / DataForSEO spend. Skipped for anonymous free-tool scans (no org).
        from ..run_guard import cooldown_until

        ready_at = cooldown_until(org)
        if ready_at is not None:
            return Response(
                {
                    "error": (
                        "This brand was analyzed in the last 24 hours. A new analysis can run once per day."
                    ),
                    "next_allowed_at": ready_at.isoformat(),
                },
                status=status.HTTP_429_TOO_MANY_REQUESTS,
            )

        # Plan cap: analyses per brand per trailing 30 days. Each one is the
        # most expensive unit of work (measured $0.30-$3 in LLM spend), so the
        # 24h cooldown alone still allows ~30/month on every plan.
        count_reached, count_msg = analysis_count_limit_reached(email, org)
        if count_reached:
            return Response(
                plan_limit_error_response_dict(count_msg),
                status=status.HTTP_403_FORBIDDEN,
            )

        # The prompts this run asks: the ones written in onboarding, else the ones the
        # brand already tracks (so a re-analysis keeps them), else none and the audit
        # writes its own.
        if verify_workspace and cleaned_prompts:
            run_prompts = list(cleaned_prompts)
        else:
            from ..plan_schedule import prompts_for
            from ..services.brand_prompts import tracked_prompts

            run_prompts = tracked_prompts(org, prompts_for(email))

        run = AnalysisRun.objects.create(
            organization=org,
            url=data["url"],
            brand_name=data.get("brand_name", ""),
            country=data.get("country", ""),
            email=email,
            run_type=data["run_type"],
            status=AnalysisRun.Status.PENDING,
            onboarding_prompts=run_prompts,
            storefront_password=data.get("storefront_password", ""),
        )

        if is_free_run:
            result_preview.start(email, data["url"])

        # Start background task
        start_analysis_task(run.id)

        return Response(
            {
                "id": run.id,
                "slug": run.slug,
                "url": run.url,
                "status": run.status,
                "message": "Analysis started",
            },
            status=status.HTTP_201_CREATED,
        )


class AnalysisRunBySlugView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        from django.db.models import Prefetch

        try:
            # RecommendationSerializer.get_can_auto_fix() reads obj.analysis_run.url,
            # so chain select_related to avoid one query per recommendation (this is
            # the public /dashboard/<slug> path — mirror AnalysisRunDetailView).
            recs_qs = Recommendation.objects.select_related("analysis_run").defer(
                "analysis_run__llm_logs", "analysis_run__onboarding_prompts"
            )
            run = (
                AnalysisRun.objects.select_related("brand_visibility", "organization")
                .prefetch_related(
                    "page_scores",
                    "competitors",  # remove this line to stop loading competitors
                    Prefetch("recommendations", queryset=recs_qs),
                )
                .get(slug=slug)
            )
        except AnalysisRun.DoesNotExist:
            return Response(
                {"error": "Project not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Self-heal orphaned runs whose background worker died, so the frontend
        # recovers instead of polling a dead run forever (see run_guard).
        from ..run_guard import maybe_fail_stale

        maybe_fail_stale(run)

        serializer = AnalysisRunDetailSerializer(run)
        return Response(serializer.data)


class AnalysisRunListView(APIView):
    # The analysing screen polls this every 3.5s to drive the progress bar, which
    # is ~1000 requests/hour for one user watching one run. Without an explicit
    # scope it inherited DEFAULT_THROTTLE_RATES["anon"] = 60/hour and ran out of
    # budget about three minutes in: the bar froze at whatever checkpoint it had
    # reached, and the 429s spilled onto every other anon-keyed endpoint for the
    # rest of the hour because that bucket is shared per IP.
    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        # Scope from the resolved caller, never from a raw query parameter. This
        # response carries ``slug`` — the capability every other run endpoint
        # accepts — so an unscoped ``org_id`` here handed out access to whichever
        # tenant happened to be at that integer PK.
        from core.auth.identity import resolve_request_email

        from ..access import resolve_scoped_org

        email, err = resolve_request_email(request)
        if err:
            return err

        org_id = request.query_params.get("org_id")
        if org_id:
            org, err = resolve_scoped_org(email, org_id)
            if err:
                return err
            runs = AnalysisRun.objects.filter(organization=org)
        else:
            runs = AnalysisRun.objects.filter(email=email)

        # Heavy JSONFields (llm_logs, onboarding_prompts) aren't in the list
        # serializer — defer them so we don't ship hundreds of KB per row.
        runs = runs.defer("llm_logs", "onboarding_prompts").order_by("-created_at")
        # Backstop against unbounded response growth (see shared.pagination).
        from shared.pagination import bounded_slice

        from ..run_guard import maybe_fail_stale

        page = list(bounded_slice(request, runs))
        # The loading screen polls this endpoint, so heal orphaned runs here too
        # (not just in the slug detail view) — otherwise a dead run reports its
        # last progress forever and the bar never recovers.
        for run in page:
            maybe_fail_stale(run)

        serializer = AnalysisRunListSerializer(page, many=True)
        return Response(serializer.data)


_RUNNING = {AnalysisRun.Status.CRAWLING, AnalysisRun.Status.ANALYZING, AnalysisRun.Status.SCORING}
SETUP_PROMPTS = 4  # what the analysing screen has room for
SETUP_COMPETITORS = 3


class LatestRunProgressView(APIView):
    """GET /runs/progress/?email= — just enough to drive the progress bar.

    The analysing screen used to poll the full run *list* every 3.5s: a page of
    up to 20 rows, each passed through ``maybe_fail_stale`` (which can write) and
    a nine-field serializer, to read one integer off ``[0]``. That is the most
    frequently hit query in the product doing ~20x the work it needs.

    This reads one row, five columns, and heals only that row. Same polling
    cadence costs a fraction of the database time and a fraction of the payload.

    Still the wrong shape long-term - the run emits ~10 discrete checkpoints, so
    a push (SSE) would deliver them in ~10 messages instead of ~85 requests - but
    that needs an ASGI server, and this one is WSGI with 8 request slots total.
    """

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        from core.auth.identity import resolve_request_email

        from ..run_guard import maybe_fail_stale

        # This endpoint returns ``slug``, so an unscoped email turned "I know your
        # address" into full access to the run behind it.
        email, err = resolve_request_email(request)
        if err:
            return err

        run = (
            AnalysisRun.objects.filter(email=email)
            .only("id", "slug", "status", "progress", "phase", "updated_at")
            .order_by("-created_at")
            .first()
        )
        if run is None:
            return Response({"found": False})

        # Heal a silently-orphaned run here too: this is now the endpoint the
        # loading screen polls, so without it a dead run reports its last
        # progress forever and the bar never recovers.
        run = maybe_fail_stale(run)
        return Response(
            {
                "found": True,
                "slug": run.slug,
                "status": run.status,
                "progress": run.progress or 0,
                # What the pipeline is doing right now. Two stages account for
                # most of the wall-clock, so a bare percentage reads as frozen.
                "phase": run.phase or "",
                # Each part's own state: they run at once and finish in any order.
                "jobs": live_jobs.read(run.id) if run.status in _RUNNING else [],
                **self._setup(request, run),
            }
        )

    def _setup(self, request, run) -> dict:
        """The brand being analysed, sent only when asked for (`setup=1`, once per visit).

        Prompts and competitors are private, so a caller who only claims an email gets none.
        """
        from core.auth.identity import verified_email

        if request.query_params.get("setup") != "1" or not verified_email(request):
            return {}
        org = run.organization
        return {
            "setup": {
                "brand": run.brand_name or (org.name if org else ""),
                "site": run.url,
                "prompts": [p for p in run.onboarding_prompts or [] if isinstance(p, str)][:SETUP_PROMPTS],
                "competitors": brand_setup.competitors(org)[:SETUP_COMPETITORS],
            }
        }


class AnalysisRunDetailView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]  # frequently loaded by analyzer pages

    def get(self, request, run_id):
        from django.db.models import Prefetch

        try:
            # Pre-load every related collection the serializer touches so the
            # response is one batch of queries instead of five sequential
            # cross-region round trips. brand_visibility is a OneToOne —
            # select_related. Reverse-FKs use prefetch_related.
            #
            # RecommendationSerializer.get_can_auto_fix() reads obj.analysis_run.url,
            # so we chain a select_related to avoid one query per recommendation.
            # We also defer llm_logs (~128 KB JSONField) on that join.
            recs_qs = Recommendation.objects.select_related("analysis_run").defer(
                "analysis_run__llm_logs", "analysis_run__onboarding_prompts"
            )
            run = (
                AnalysisRun.objects.select_related("brand_visibility", "organization")
                .prefetch_related(
                    "page_scores",
                    "competitors",
                    Prefetch("recommendations", queryset=recs_qs),
                )
                .get(pk=run_id)
            )
        except AnalysisRun.DoesNotExist:
            return Response(
                {"error": "Analysis run not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        serializer = AnalysisRunDetailSerializer(run)
        return Response(serializer.data)


class AnalysisRunStatusView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]  # No throttling — this is a polling endpoint

    def get(self, request, run_id):
        try:
            run = AnalysisRun.objects.get(pk=run_id)
        except AnalysisRun.DoesNotExist:
            return Response(
                {"error": "Analysis run not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        return Response(
            {
                "id": run.id,
                "status": run.status,
                "progress": run.progress,
            }
        )


def _prompt_benchmark_rows(run) -> list[dict]:
    """The run's tracked buyer prompts and how each engine answered them.

    These are the ``PromptTrack`` rows — the brand-specific questions a buyer
    actually asks. The report already carried ``ai_probes``, but those are the
    generic ``INDUSTRY_PROBES`` templates, so the export never showed the
    prompts the product is built around.

    Reports "not measured" separately from "not mentioned". An engine that
    errors persists an empty ``response_text`` with ``brand_mentioned=False``
    (see pipeline.prompt_tracker.fire_prompt_across_engines), which is
    indistinguishable from a genuine absence. Presenting a failed probe as an
    absence overstates the finding, so a prompt no engine answered says so.
    """
    tracks = (
        run.prompt_tracks.filter(deleted_at__isnull=True)
        .prefetch_related("results", "results__citations")
        .order_by("-score", "id")
    )

    rows: list[dict] = []
    for track in tracks:
        engines: list[dict] = []
        answered = 0
        # dict, not set — preserves citation order so the most prominent
        # sources lead the "cited instead" list.
        cited: dict[str, None] = {}

        for result in track.results.all():
            has_answer = bool((result.response_text or "").strip())
            if has_answer:
                answered += 1
            engines.append(
                {
                    "label": result.get_engine_display(),
                    "mentioned": result.brand_mentioned,
                    "answered": has_answer,
                }
            )
            for citation in result.citations.all():
                if citation.domain and not citation.is_brand:
                    cited.setdefault(citation.domain, None)

        rows.append(
            {
                "prompt": track.prompt_text,
                "intent": track.get_intent_display(),
                "prompt_type": track.get_prompt_type_display(),
                "engines": engines,
                "mentions": sum(1 for engine in engines if engine["mentioned"]),
                "measured": answered > 0,
                "cited_domains": list(cited)[:6],
            }
        )
    return rows


class ExportPDFView(APIView):
    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def get(self, request, run_id):
        return self.post(request, run_id)

    def post(self, request, run_id):
        try:
            run = AnalysisRun.objects.get(pk=run_id)
        except AnalysisRun.DoesNotExist:
            return Response(
                {"error": "Analysis run not found."},
                status=status.HTTP_404_NOT_FOUND,
            )

        if run.status != AnalysisRun.Status.COMPLETE:
            return Response(
                {"error": "Analysis must be complete before exporting."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            import io

            from django.template.loader import render_to_string
            from xhtml2pdf import pisa

            from ..pipeline.utils import extract_domain
            from ..services.answer_metrics import norm_domain
            from ..services.overview_kpis import player_visibility
            from ..services.prompt_kpis import DEFAULT_DAYS, prompt_kpis, window_for_days

            main_page = run.page_scores.filter(url=run.url).first()
            recommendations = run.recommendations.all()

            # Headline numbers: the Overview KPIs (the GEO score is retired).
            kpis = prompt_kpis(run, window_for_days(DEFAULT_DAYS))  # last 30 days
            kpi_rows = [
                {
                    "label": "AI visibility",
                    "help": "Share of AI answers that name the brand",
                    "value": kpis["ai_visibility"]["value"],
                    "unit": "%",
                },
                {
                    "label": "Share of voice",
                    "help": "The brand's mentions as a share of all tracked brands' mentions",
                    "value": kpis["share_of_voice"]["value"],
                    "unit": "%",
                },
                {
                    "label": "Citation share",
                    "help": "Links in AI answers pointing to the brand's site",
                    "value": kpis["citation_share"]["value"],
                    "unit": "%",
                },
                {
                    "label": "Sentiment",
                    "help": "How positively AI describes the brand, 0-100 (50 neutral)",
                    "value": kpis["sentiment"]["value"],
                    "unit": "",
                },
                {
                    "label": "AI traffic",
                    "help": "Visits from AI engines (Google Analytics)",
                    "value": kpis["ai_traffic"]["value"],
                    "unit": " visits",
                },
            ]
            visibility_by_domain = {
                p["domain"]: p["visibility"] for p in player_visibility(run) if not p["is_brand"]
            }
            competitors = [
                {
                    "name": c.name,
                    "url": c.url,
                    "visibility": visibility_by_domain.get(norm_domain(extract_domain(c.url or ""))),
                }
                for c in run.competitors.all()
            ]

            # Sort recommendations: critical → high → medium → low.
            priority_order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
            recommendations = sorted(
                recommendations,
                key=lambda r: (priority_order.get(getattr(r, "priority", "low"), 4), r.id),
            )

            context = {
                "run": run,
                "main_page": main_page,
                "kpi_rows": kpi_rows,
                "recommendations": recommendations,
                "competitors": competitors,
                "prompt_tracks": _prompt_benchmark_rows(run),
            }

            html_string = render_to_string("analyzer/report.html", context)

            pdf_buffer = io.BytesIO()
            pisa_status = pisa.CreatePDF(html_string, dest=pdf_buffer, encoding="utf-8")

            if pisa_status.err:
                logger.error("PDF generation error for run %d: %s", run_id, pisa_status.err)
                return Response(
                    {"error": "PDF generation failed."},
                    status=status.HTTP_500_INTERNAL_SERVER_ERROR,
                )

            pdf_buffer.seek(0)
            response = HttpResponse(pdf_buffer.read(), content_type="application/pdf")
            response["Content-Disposition"] = f'attachment; filename="geo-analysis-{run.id}.pdf"'
            return response

        except ImportError as exc:
            logger.error("PDF export import error: %s", exc)
            return Response(
                {"error": "PDF export library not available."},
                status=status.HTTP_501_NOT_IMPLEMENTED,
            )
        except Exception as exc:
            logger.error("PDF export failed for run %d: %s", run_id, exc, exc_info=True)
            return Response(
                {"error": "PDF generation failed.", "detail": str(exc)},
                status=status.HTTP_500_INTERNAL_SERVER_ERROR,
            )


class ScoreHistoryView(APIView):
    """GET /api/analyzer/runs/history/?email=&org_id=

    The brand's AI visibility per completed analysis, with the change from the one before."""

    permission_classes = [AllowAny]

    def get(self, request):
        # Same leak as AnalysisRunListView: ``org_id`` is a sequential PK and every
        # row below carries ``slug``, which unlocks the whole runs/s/<slug>/ family.
        from core.auth.identity import resolve_request_email

        from ..access import resolve_scoped_org

        email, err = resolve_request_email(request)
        if err:
            return err

        org_id = request.query_params.get("org_id")
        if org_id:
            org, err = resolve_scoped_org(email, org_id)
            if err:
                return err
            qs = AnalysisRun.objects.filter(organization=org, status="complete")
        else:
            qs = AnalysisRun.objects.filter(email=email, status="complete")

        # Order by when the run finished updating (score finalized); expose that as `date`
        # so the chart shows distinct points per analysis, not just calendar day.
        # Cap to the most recent N points (backstop) but keep ascending order so the
        # delta computation below is correct.
        from shared.pagination import MAX_LIST_LIMIT

        # AI visibility per analysis (the Overview KPI; the GEO score is retired).
        from ..services.overview_kpis import brand_visibility

        recent = list(qs.order_by("-updated_at").prefetch_related("competitors")[:MAX_LIST_LIMIT])
        result = []
        prev = None
        for run in reversed(recent):
            visibility = brand_visibility(run)
            delta = round(visibility - prev, 1) if visibility is not None and prev is not None else None
            pct = round((visibility - prev) / prev * 100, 1) if delta is not None and prev else None
            result.append(
                {
                    "id": run.id,
                    "date": run.updated_at.isoformat(),
                    "created_at": run.created_at.isoformat(),
                    "ai_visibility": visibility,
                    "slug": run.slug,
                    "delta_from_previous": delta,
                    "percent_change_from_previous": pct,
                }
            )
            if visibility is not None:
                prev = visibility
        return Response(result)


class ScheduledAnalysisView(APIView):
    """GET/POST /api/analyzer/schedule/

    Both halves resolve the caller's agency and require that the caller actually
    owns ``org_id``. Without that check ``org_id`` is a sequential integer and
    ``email`` is unauthenticated, so anyone could (a) read a brand's
    ``last_run_slug`` — which unlocks the whole ``runs/s/<slug>/`` family — and
    (b) enroll any brand into a recurring analysis whose digest emails land in
    their own inbox.
    """

    permission_classes = [AllowAny]

    @staticmethod
    def _owned_org(email: str, org_id, *, write: bool = False) -> Organization | None:
        """The org ``email`` may act on, or None.

        Delegates to ``access.resolve_scoped_org`` so there is one implementation of
        "which orgs may this caller touch" rather than a private copy that drifts.
        ``write`` separates reading a brand's schedule from enrolling it in one.
        """
        from ..access import resolve_scoped_org

        org, err = resolve_scoped_org(email, org_id, write=write)
        return None if err else org

    def get(self, request):
        from core.auth.identity import resolve_request_email

        email, err = resolve_request_email(request)
        if err:
            return err
        org_id = request.query_params.get("org_id")
        if not org_id:
            return Response({"error": "org_id required."}, status=status.HTTP_400_BAD_REQUEST)

        if self._owned_org(email, org_id) is None:
            return Response(
                {"detail": "Brand not found for this account.", "code": "not_found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        from ..models import ScheduledAnalysis

        schedule = ScheduledAnalysis.objects.filter(organization_id=org_id, email=email).first()
        if schedule is None:
            return Response(None, status=status.HTTP_200_OK)

        from ..serializers import ScheduledAnalysisSerializer

        return Response(ScheduledAnalysisSerializer(schedule).data)

    def post(self, request):
        from core.auth.identity import resolve_request_email

        email, err = resolve_request_email(request)
        if err:
            return err
        org_id = request.data.get("org_id")
        url = request.data.get("url", "").strip()
        brand_name = request.data.get("brand_name", "").strip()
        frequency = request.data.get("frequency", "weekly")
        is_active = request.data.get("is_active", True)
        run_at_raw = request.data.get("run_at")  # optional ISO datetime

        if not org_id or not url:
            return Response({"error": "org_id and url required."}, status=status.HTTP_400_BAD_REQUEST)

        from ..models import ScheduledAnalysis

        if frequency not in ScheduledAnalysis.Frequency.values:
            return Response(
                {"error": f"frequency must be one of {', '.join(ScheduledAnalysis.Frequency.values)}."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Enrolling a brand in recurring analysis spends the owner's quota and
        # mails them a digest, so this arm is admin-only where the GET above is not.
        org = self._owned_org(email, org_id, write=True)
        if org is None:
            return Response(
                {"detail": "Brand not found for this account.", "code": "not_found"},
                status=status.HTTP_404_NOT_FOUND,
            )

        # Parse explicit run_at when provided, else derive from frequency
        next_run_at = None
        if run_at_raw:
            from django.utils.dateparse import parse_datetime

            parsed = parse_datetime(str(run_at_raw))
            if not parsed:
                return Response(
                    {"error": "run_at must be an ISO datetime."}, status=status.HTTP_400_BAD_REQUEST
                )
            if timezone.is_naive(parsed):
                parsed = timezone.make_aware(parsed, timezone.get_current_timezone())
            if parsed <= timezone.now():
                return Response(
                    {"error": "run_at must be in the future."}, status=status.HTTP_400_BAD_REQUEST
                )
            next_run_at = parsed
        else:
            if frequency == "once":
                return Response(
                    {"error": "run_at is required when frequency=once."}, status=status.HTTP_400_BAD_REQUEST
                )
            from ..scheduled_runs import FREQUENCY_INTERVAL

            next_run_at = timezone.now() + FREQUENCY_INTERVAL[frequency]

        schedule, created = ScheduledAnalysis.objects.update_or_create(
            organization=org,
            email=email,
            defaults={
                "url": url,
                "brand_name": brand_name,
                "frequency": frequency,
                "is_active": is_active,
                "next_run_at": next_run_at,
            },
        )
        from ..serializers import ScheduledAnalysisSerializer

        return Response(
            ScheduledAnalysisSerializer(schedule).data,
            status=status.HTTP_200_OK if not created else status.HTTP_201_CREATED,
        )


class AgentLogView(APIView):
    """GET /runs/s/<slug>/agent-log/  — stub; returns empty entries + integration slots."""

    permission_classes = [AllowAny]

    def get(self, request, slug):
        from django.shortcuts import get_object_or_404

        from ..models import AgentLogEntry
        from ..serializers import AgentLogEntrySerializer

        run = get_object_or_404(AnalysisRun, slug=slug)
        entries = AgentLogEntry.objects.filter(analysis_run=run).order_by("-ts")[:100]
        return Response(
            {
                "entries": AgentLogEntrySerializer(entries, many=True).data,
                "integrations": [
                    {
                        "name": "Cloudflare Logpush",
                        "key": "cloudflare",
                        "connected": False,
                        "status": "coming_soon",
                    },
                    {
                        "name": "Vercel Edge Logs",
                        "key": "vercel",
                        "connected": False,
                        "status": "coming_soon",
                    },
                ],
            }
        )
