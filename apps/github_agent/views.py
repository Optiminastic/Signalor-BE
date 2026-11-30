"""
GitHub Agent API.

Run-scoped endpoints live under ``/api/github/runs/s/<slug>/...`` (resolved by
the public AnalysisRun slug, same convention as the analyzer/blog routes). Two
global endpoints are unscoped: the App install ``callback/`` and the
``webhook/``.
"""

import json
import logging

from django.conf import settings
from django.utils.decorators import method_decorator
from django.views.decorators.csrf import csrf_exempt
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from apps.analyzer.models import AnalysisRun
from apps.integrations.github import auth, repo_match  # noqa: F401
from apps.organizations.models import Organization
from apps.organizations.utils import normalize_url
from apps.remediation.services import fixable, fixers  # noqa: F401  (fixers used in helpers)
from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

from . import tasks
from .models import GithubFixJob, GithubInstallation
from .services import webhook  # noqa: F401

logger = logging.getLogger("apps")


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #
def _get_run(slug: str) -> AnalysisRun | None:
    return AnalysisRun.objects.filter(slug=slug).select_related("organization").first()


def _org_id_param(request) -> int | None:
    """The selected brand's org id from the query string or body, if numeric."""
    raw = request.query_params.get("org_id") or ""
    if not raw and hasattr(request, "data") and isinstance(request.data, dict):
        raw = request.data.get("org_id") or ""
    raw = str(raw).strip()
    return int(raw) if raw.isdigit() else None


def _org_for_email(email: str, org_id: int | None = None) -> Organization | None:
    """Resolve the brand this request is about.

    ``org_id`` is the brand selected in the dashboard and wins when supplied. It
    is matched together with ``owner_email`` so a caller can never resolve another
    account's organization by guessing an id.

    Without ``org_id`` this falls back to the account's OLDEST org. That fallback
    must match ``integrations._get_org_or_400`` exactly: it previously relied on
    ``Organization.Meta.ordering = ["-created_at"]`` and so returned the NEWEST
    org, which meant one brand's Integrations page could show its GitHub state
    from one organization and its GA/GSC state from another.
    """
    email = (email or "").strip().lower()
    if not email:
        return None
    qs = Organization.objects.filter(owner_email=email)
    if org_id:
        return qs.filter(pk=org_id).first()
    return qs.order_by("id").first()


def _default_branch_for(repos: list[dict], full_name: str) -> str:
    """The chosen repo's default branch (they are not all "main")."""
    for repo in repos or []:
        if repo.get("full_name") == full_name:
            return repo.get("default_branch") or "main"
    return "main"


def _resolve_target_repo(installation_id: int, org: Organization | None, repos: list[dict]) -> dict:
    """Decide which granted repo this installation should open fix PRs against.

    Order of precedence:

    1. An existing **locked** pick, as long as the installation still grants it.
       This is what stops a re-install, or any later callback, from moving fix
       PRs to a different repository behind the user's back.
    2. A confident domain match (see ``services/repo_match``), which is then
       locked so it stays put.
    3. Nothing — the caller leaves the target empty and the product asks the user
       to choose. Opening a PR on the wrong repo is worse than opening none.
    """
    repo_names = [r.get("full_name", "") for r in repos if r.get("full_name")]
    existing = GithubInstallation.objects.filter(installation_id=installation_id).first()
    if existing and existing.repo_locked and existing.repo_full_name in repo_names:
        return {
            "repo_full_name": existing.repo_full_name,
            "locked": True,
            "detection": existing.repo_detection or {},
        }

    picked = repo_match.pick_repo(
        repos,
        normalize_url(org.url) if org else "",
        org.name if org else "",
    )
    # One granted repo is unambiguous by construction, whatever it is called.
    if not picked["repo_full_name"] and len(repo_names) == 1:
        picked = {
            "repo_full_name": repo_names[0],
            "confident": True,
            "reason": "The installation grants exactly one repository.",
            "candidates": picked.get("candidates", []),
        }
    return {
        "repo_full_name": picked["repo_full_name"],
        "locked": bool(picked["confident"] and picked["repo_full_name"]),
        "detection": picked,
    }


def _active_installation_for_org(org_id) -> GithubInstallation | None:
    if not org_id:
        return None
    return (
        GithubInstallation.objects.filter(is_active=True, organization_id=org_id)
        .order_by("-created_at")
        .first()
    )


def _active_installation_for(run: AnalysisRun) -> GithubInstallation | None:
    qs = GithubInstallation.objects.filter(is_active=True)
    if run.organization_id:
        inst = qs.filter(organization_id=run.organization_id).order_by("-created_at").first()
        if inst:
            return inst
    return qs.filter(connect_slug=run.slug).order_by("-created_at").first()


def _run_fixable_findings(run) -> dict:
    """{finding_code: title} for this run's recommendations the agent can fix."""
    out: dict[str, str] = {}
    for rec in run.recommendations.all():
        code = rec.finding_code
        if fixable.is_agent_fixable(code) and code not in out:
            out[code] = rec.title or code
    return out


def _job_dict(job: GithubFixJob) -> dict:
    return {
        "id": job.id,
        "status": job.status,
        "finding_codes": job.finding_codes,
        # Lets the dashboard bind a PR to the one action it was raised for
        # rather than to every action sharing its finding code.
        "recommendation_id": job.recommendation_id,
        "pr_number": job.pr_number,
        "pr_url": job.pr_url,
        "files_changed": job.files_changed,
        "reasoning": job.reasoning,
        "error_message": job.error_message,
        "score_before": job.score_before,
        "score_after": job.score_after,
        "created_at": job.created_at.isoformat(),
        "updated_at": job.updated_at.isoformat(),
    }


# --------------------------------------------------------------------------- #
# connect / install
# --------------------------------------------------------------------------- #
class GithubInstallURLView(APIView):
    """GET runs/s/<slug>/install-url/ — URL to send the user to GitHub's install page."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run = _get_run(slug)
        if not run:
            return Response({"error": "Run not found."}, status=status.HTTP_404_NOT_FOUND)
        if not auth.is_configured() or not settings.GITHUB_APP_SLUG:
            return Response(
                {"error": "GitHub App is not configured on the server."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        url = f"https://github.com/apps/{settings.GITHUB_APP_SLUG}/installations/new?state={run.slug}"
        return Response({"install_url": url})


class GithubOrgInstallURLView(APIView):
    """GET install-url/?email=<e> — org-scoped install URL (used during onboarding,
    before any AnalysisRun exists). State is ``org_<orgId>`` so the callback links the
    install to the organization rather than a single run."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        if not auth.is_configured() or not settings.GITHUB_APP_SLUG:
            return Response(
                {"error": "GitHub App is not configured on the server."},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        org = _org_for_email(request.query_params.get("email", ""), _org_id_param(request))
        if not org:
            return Response(
                {"error": "No organization for this email."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        url = f"https://github.com/apps/{settings.GITHUB_APP_SLUG}/installations/new?state=org_{org.id}"
        return Response({"install_url": url})


class GithubOrgStatusView(APIView):
    """GET status/?email=<e>&org_id=<id> — the selected brand's connection state.

    ``org_id`` scopes the answer to one brand. Without it the account's first
    brand is used, which is why every brand used to report the same GitHub state.
    """

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        org = _org_for_email(request.query_params.get("email", ""), _org_id_param(request))
        inst = _active_installation_for_org(org.id) if org else None
        detection = (inst.repo_detection if inst else None) or {}
        return Response(
            {
                "configured": auth.is_configured(),
                "connected": bool(inst),
                "repo_full_name": inst.repo_full_name if inst else "",
                "repositories": inst.repositories if inst else [],
                # Pinned to this repo, so callbacks can't move it.
                "repo_locked": bool(inst.repo_locked) if inst else False,
                # Empty when the install granted several repos and none clearly
                # matches the brand — the UI must ask the user to choose.
                "needs_repo_choice": bool(inst and not inst.repo_full_name),
                "repo_reason": detection.get("reason", ""),
            }
        )


class GithubOrgDisconnectView(APIView):
    """POST disconnect/?email= — unlink the org's GitHub App installation (onboarding).

    Deactivates the active installation on our side so the user can reconnect a
    different repo. It does NOT uninstall the App on GitHub — the user manages that
    from GitHub; this just clears the SignalorAI link.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request):
        email = request.query_params.get("email", "") or request.data.get("email", "")
        org = _org_for_email(email, _org_id_param(request))
        if not org:
            return Response(
                {"error": "No organization for this email."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        inst = _active_installation_for_org(org.id)
        if inst:
            inst.is_active = False
            inst.save(update_fields=["is_active", "updated_at"])
        return Response({"disconnected": True})


class GithubOrgSelectRepoView(APIView):
    """POST select-repo/?email= {repo_full_name} — choose which granted repo
    SignalorAI targets for auto-fix PRs.

    When the App is installed on "all repositories" (or several), we can't guess
    which one to use — this lets the user pick from the repos the install actually
    granted. The chosen repo must be one of them (never trust the client's value).
    """

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def post(self, request):
        email = request.query_params.get("email", "") or request.data.get("email", "")
        repo = (request.data.get("repo_full_name") or "").strip()
        org = _org_for_email(email, _org_id_param(request))
        if not org:
            return Response({"error": "No organization for this email."}, status=status.HTTP_400_BAD_REQUEST)
        inst = _active_installation_for_org(org.id)
        if not inst:
            return Response(
                {"error": "No GitHub connection for this organization."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if repo not in (inst.repositories or []):
            return Response(
                {"error": "That repository isn't part of this GitHub installation."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        # An explicit choice pins the target: later install callbacks must not
        # move fix PRs somewhere else.
        inst.repo_full_name = repo
        inst.repo_locked = True
        inst.repo_detection = {
            "repo_full_name": repo,
            "confident": True,
            "reason": "Chosen manually.",
            "candidates": (inst.repo_detection or {}).get("candidates", []),
        }
        inst.save(update_fields=["repo_full_name", "repo_locked", "repo_detection", "updated_at"])
        return Response({"repo_full_name": inst.repo_full_name, "repo_locked": True})


class GithubCallbackView(APIView):
    """GET callback/ — GitHub redirects here after the user installs the App."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request):
        installation_id = request.query_params.get("installation_id")
        # state is either a run slug (Fixes page) or "org_<id>" (onboarding).
        state = request.query_params.get("state", "")
        frontend = settings.FRONTEND_BASE_URL

        if not installation_id:
            return self._redirect(frontend, state, "error")

        # This is GitHub redirecting a browser here, so ANY failure (bad GitHub
        # API call, a state that references an org this environment doesn't have —
        # e.g. a localhost onboarding hitting the prod callback — a DB error) must
        # bounce back to the frontend with an error flag, never a raw 500.
        try:
            self._link_installation(int(installation_id), state)
        except Exception:
            logger.exception("GitHub callback failed (installation_id=%s, state=%s)", installation_id, state)
            return self._redirect(frontend, state, "error")
        return self._redirect(frontend, state, "connected")

    @staticmethod
    def _link_installation(installation_id: int, state: str) -> None:
        repos = auth.list_installation_repos(installation_id)
        repo_names = [r.get("full_name", "") for r in repos if r.get("full_name")]
        owner = repos[0].get("owner", {}) if repos else {}

        # Resolve which org/run this install belongs to from the state.
        if state.startswith("org_"):
            org_id = int(state[4:])
            # Guard the FK: an org id that isn't in THIS database (dev/prod
            # mismatch) would otherwise fail the insert with a dangling FK 500.
            if not Organization.objects.filter(pk=org_id).exists():
                raise ValueError(f"onboarding org {org_id} not found in this environment")
            connect_slug = ""
        else:
            run = _get_run(state) if state else None
            org_id = run.organization_id if run else None
            connect_slug = state

        org = Organization.objects.filter(pk=org_id).first() if org_id else None
        target = _resolve_target_repo(installation_id, org, repos)

        GithubInstallation.objects.update_or_create(
            installation_id=installation_id,
            defaults={
                "organization_id": org_id,
                "connect_slug": connect_slug,
                "account_login": owner.get("login", ""),
                "account_type": owner.get("type", ""),
                "repo_full_name": target["repo_full_name"],
                "repositories": repo_names,
                # The branch must come from the repo we actually target, not from
                # whichever repo GitHub listed first — they can differ (main/master).
                "default_branch": _default_branch_for(repos, target["repo_full_name"]),
                "repo_locked": target["locked"],
                "repo_detection": target["detection"],
                "is_active": True,
            },
        )

    @staticmethod
    def _redirect(frontend: str, state: str, result: str):
        from urllib.parse import urlencode

        from django.shortcuts import redirect

        # Land every install on the self-closing /github/callback page: the popup
        # closes itself and the opener (onboarding wizard / Integrations page /
        # Fixes page) reacts to the connection status it's already polling. `next`
        # is only used when this isn't a popup (a popup-blocked full redirect).
        if state.startswith("org_"):
            next_path = "/dashboard"
        elif state:
            next_path = f"/dashboard/{state}"
        else:
            next_path = "/dashboard"
        query = urlencode({"status": result, "next": next_path})
        return redirect(f"{frontend}/github/callback?{query}")


class GithubDisconnectView(APIView):
    """POST runs/s/<slug>/disconnect/ — deactivate the linked installation."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        run = _get_run(slug)
        if not run:
            return Response({"error": "Run not found."}, status=status.HTTP_404_NOT_FOUND)
        inst = _active_installation_for(run)
        if inst:
            inst.is_active = False
            inst.save(update_fields=["is_active", "updated_at"])
        return Response({"disconnected": True})


# --------------------------------------------------------------------------- #
# status / fix / jobs
# --------------------------------------------------------------------------- #
class GithubStatusView(APIView):
    """GET runs/s/<slug>/status/ — connection state + recent fix jobs."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug):
        run = _get_run(slug)
        if not run:
            return Response({"error": "Run not found."}, status=status.HTTP_404_NOT_FOUND)
        inst = _active_installation_for(run)
        # Reconcile here too, not only on the jobs endpoint. This is the status
        # the dashboard's fix table reads, and without it an already-merged PR
        # reported "open" for ever whenever the pull_request webhook was
        # unconfigured or undelivered. pr_sync throttles itself (once per job
        # per minute, capped per request), so this stays cheap.
        from .services.pr_sync import reconcile

        jobs = reconcile(
            list(
                GithubFixJob.objects.filter(analysis_run=run)
                .select_related("installation")
                .order_by("-created_at")[:20]
            )
        )

        # AI fixability triage — only when a repo is connected (the label is only
        # actionable then). Cached per run, so this LLM call is rare.
        fixability: dict = {}
        if inst:
            from apps.remediation.services.fixability import classify_fixability

            findings = [
                {"finding_code": r.finding_code, "title": r.title, "description": r.description}
                for r in run.recommendations.all()
                if r.finding_code
            ]
            fixability = classify_fixability(slug, inst.repo_profile or {}, findings)

        return Response(
            {
                "configured": auth.is_configured(),
                "connected": bool(inst),
                "repo_full_name": inst.repo_full_name if inst else "",
                "repositories": inst.repositories if inst else [],
                # From the stored repo profile ("nextjs" / "unknown"); lets the dashboard pick the
                # right tracking setup (server-side for Next.js).
                "framework": (inst.repo_profile or {}).get("framework", "") if inst else "",
                "supported_findings": _run_fixable_findings(run),
                "fixability": fixability,
                "jobs": [_job_dict(j) for j in jobs],
            }
        )


class GithubFixView(APIView):
    """POST runs/s/<slug>/fix/ {finding_codes:[...]} — open a fix PR."""

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        run = _get_run(slug)
        if not run:
            return Response({"error": "Run not found."}, status=status.HTTP_404_NOT_FOUND)

        inst = _active_installation_for(run)
        if not inst:
            return Response(
                {"error": "No GitHub repo connected for this project."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        raw_codes = request.data.get("finding_codes") or []
        if not isinstance(raw_codes, list):
            return Response({"error": "finding_codes must be a list."}, status=status.HTTP_400_BAD_REQUEST)
        codes = [c for c in raw_codes if fixable.is_agent_fixable(c)]
        if not codes:
            return Response(
                {"error": "No auto-fixable findings in request."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        raw_rec = request.data.get("recommendation_id")
        try:
            recommendation_id = int(raw_rec) if raw_rec not in (None, "") else None
        except (TypeError, ValueError):
            recommendation_id = None

        # Dedup on the ACTION, not the finding class. Keyed on the code alone,
        # one open "geo_prompt_lost" PR blocked every other prompt action from
        # being fixed at all — they share the code and differ only by target.
        inflight = GithubFixJob.objects.filter(
            analysis_run=run,
            status__in=[
                GithubFixJob.Status.PENDING,
                GithubFixJob.Status.RUNNING,
                GithubFixJob.Status.OPEN,
            ],
        )
        if recommendation_id is not None:
            inflight = inflight.filter(recommendation_id=recommendation_id)
        else:
            # No target named: fall back to the old class-wide rule, so a caller
            # fixing a whole finding still cannot open two PRs for it.
            inflight = inflight.filter(recommendation_id__isnull=True)

        busy = {c for j in inflight for c in (j.finding_codes or [])}
        fresh = [c for c in codes if c not in busy]
        if not fresh:
            return Response(
                {"error": "A pull request for this action is already open."},
                status=status.HTTP_409_CONFLICT,
            )

        # One PR per finding: a job (and its own branch/PR) per code.
        created = []
        for code in fresh:
            job = GithubFixJob.objects.create(
                installation=inst,
                analysis_run=run,
                finding_codes=[code],
                recommendation_id=recommendation_id,
                score_before=run.composite_score,
                status=GithubFixJob.Status.PENDING,
            )
            tasks.start_fix_job(job.id)
            created.append({"finding_code": code, "job_id": job.id, "status": job.status})
        return Response({"jobs": created}, status=status.HTTP_202_ACCEPTED)


# A content PR is a handful of focused text/metadata changes. Anything past this
# is a mis-generated payload, not a real request — reject it before it reaches
# the fix agent.
MAX_CONTENT_EDITS = 40


class GithubContentFixView(APIView):
    """POST runs/s/<slug>/content-pr/ — open a PR applying Content-Optimisation edits.

    Body: {"url": "...", "edits": [{"kind": "text"|"metadata", "field"?, "original", "new"}]}.
    Used when a Next.js (GitHub) repo is connected instead of a CMS plugin.
    """

    permission_classes = [AllowAny]
    throttle_classes = [ExpensiveThrottle]

    def post(self, request, slug):
        run = _get_run(slug)
        if not run:
            return Response({"error": "Run not found."}, status=status.HTTP_404_NOT_FOUND)

        inst = _active_installation_for(run)
        if not inst:
            return Response(
                {"error": "No GitHub repo connected for this project."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        page_url = (request.data.get("url") or "").strip()
        raw_edits = request.data.get("edits")
        if not isinstance(raw_edits, list) or not raw_edits:
            return Response({"error": "edits must be a non-empty list."}, status=status.HTTP_400_BAD_REQUEST)
        # A content PR should be a handful of focused text/metadata changes. Reject
        # a runaway payload (e.g. a mis-generated per-word diff) up front so we
        # never hand the fix agent thousands of edits — that blows the context
        # window, the cost, and the per-PR file guard downstream.
        if len(raw_edits) > MAX_CONTENT_EDITS:
            return Response(
                {
                    "error": (
                        f"Too many edits ({len(raw_edits)}). Send at most {MAX_CONTENT_EDITS} "
                        "focused text/metadata changes per content PR."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        edits: list[dict] = []
        for e in raw_edits:
            if not isinstance(e, dict):
                continue
            new = (e.get("new") or "").strip()
            if not new:
                continue
            if e.get("kind") == "metadata":
                field = "description" if e.get("field") == "description" else "title"
                edits.append(
                    {
                        "kind": "metadata",
                        "url": page_url,
                        "field": field,
                        "original": (e.get("original") or "").strip(),
                        "new": new,
                    }
                )
            else:
                original = (e.get("original") or "").strip()
                if not original or original == new:
                    continue
                edits.append({"kind": "text", "url": page_url, "original": original, "new": new})

        if not edits:
            return Response(
                {"error": "No valid edits (need non-empty new text that differs from the original)."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        job = GithubFixJob.objects.create(
            installation=inst,
            analysis_run=run,
            finding_codes=["content_update"],
            content_edits=edits,
            score_before=run.composite_score,
            status=GithubFixJob.Status.PENDING,
        )
        tasks.start_fix_job(job.id)
        return Response({"job_id": job.id, "status": job.status}, status=status.HTTP_202_ACCEPTED)


class GithubJobsView(APIView):
    """GET runs/s/<slug>/jobs/ and jobs/<id>/ — poll fix-job status."""

    permission_classes = [AllowAny]
    throttle_classes = [PollingThrottle]

    def get(self, request, slug, job_id=None):
        run = _get_run(slug)
        if not run:
            return Response({"error": "Run not found."}, status=status.HTTP_404_NOT_FOUND)
        # Reconcile before serializing: the merged/closed transition arrives on
        # the pull_request webhook, so a deployment whose webhook is unconfigured
        # or undelivered showed "PR Open" indefinitely for an already-merged PR.
        from .services.pr_sync import reconcile

        if job_id is not None:
            job = (
                GithubFixJob.objects.filter(analysis_run=run, pk=job_id)
                .select_related("installation")
                .first()
            )
            if not job:
                return Response({"error": "Job not found."}, status=status.HTTP_404_NOT_FOUND)
            return Response(_job_dict(reconcile([job])[0]))
        jobs = list(
            GithubFixJob.objects.filter(analysis_run=run)
            .select_related("installation")
            .order_by("-created_at")[:50]
        )
        return Response({"jobs": [_job_dict(j) for j in reconcile(jobs)]})


# --------------------------------------------------------------------------- #
# webhook
# --------------------------------------------------------------------------- #
@method_decorator(csrf_exempt, name="dispatch")
class GithubWebhookView(APIView):
    """POST webhook/ — GitHub events. Signature-verified, no auth/throttle."""

    permission_classes = [AllowAny]

    def post(self, request):
        signature = request.headers.get("X-Hub-Signature-256", "")
        if not webhook.verify_signature(request.body, signature):
            return Response({"error": "Invalid signature."}, status=status.HTTP_401_UNAUTHORIZED)
        event = request.headers.get("X-GitHub-Event", "")
        try:
            payload = json.loads(request.body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return Response({"error": "Invalid payload."}, status=status.HTTP_400_BAD_REQUEST)
        try:
            webhook.handle_event(event, payload)
        except Exception as exc:  # noqa: BLE001
            logger.error("Webhook handling error (%s): %s", event, exc)
        return Response({"ok": True})
