"""
GitHub webhook handling: verify the signature, then react to the events we
subscribe to (pull_request, installation). On merge we flip the job to MERGED
and kick off a re-crawl so the score-after can be recorded.
"""

import hashlib
import hmac
import logging

from django.conf import settings

from ..models import GithubFixJob, GithubInstallation

logger = logging.getLogger("apps")


def verify_signature(body: bytes, signature_header: str) -> bool:
    """Constant-time HMAC-SHA256 check against GITHUB_WEBHOOK_SECRET."""
    secret = settings.GITHUB_WEBHOOK_SECRET or ""
    if not secret or not signature_header:
        return False
    if not signature_header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature_header)


def handle_event(event: str, payload: dict) -> None:
    """Dispatch a verified webhook payload."""
    if event == "pull_request":
        _handle_pull_request(payload)
    elif event == "installation":
        _handle_installation(payload)
    # other events ignored for v1


def _handle_pull_request(payload: dict) -> None:
    action = payload.get("action")
    pr = payload.get("pull_request") or {}
    number = pr.get("number")
    if number is None:
        return

    # Scope to the repository the event came from. PR numbers are per-repo, so
    # matching on the number ALONE crossed tenants: merging #7 in one customer's
    # repo could flip a different customer's #7 to merged and fire a re-crawl on
    # their run. Identity here is (installation, pr_number), never the number.
    jobs = GithubFixJob.objects.filter(pr_number=number).select_related("analysis_run", "installation")
    installation_id = ((payload.get("installation") or {}).get("id")) or None
    repo_full_name = ((payload.get("repository") or {}).get("full_name") or "").strip()

    if installation_id:
        jobs = jobs.filter(installation__installation_id=installation_id)
    elif repo_full_name:
        jobs = jobs.filter(installation__repo_full_name__iexact=repo_full_name)
    else:
        # Unattributable event. Doing nothing is correct: acting on it would mean
        # guessing which customer it belongs to.
        logger.warning("github webhook: pull_request #%s has no installation or repo", number)
        return

    job = jobs.order_by("-created_at").first()
    if not job:
        return

    if action == "closed":
        if pr.get("merged"):
            job.status = GithubFixJob.Status.MERGED
            job.save(update_fields=["status", "updated_at"])
            _trigger_recrawl(job)
        else:
            job.status = GithubFixJob.Status.CLOSED
            job.save(update_fields=["status", "updated_at"])
    elif action == "reopened" and job.status == GithubFixJob.Status.CLOSED:
        # Closed then reopened: it is awaiting a merge again, and leaving it
        # CLOSED would strand it in a state nothing ever revisits.
        job.status = GithubFixJob.Status.OPEN
        job.save(update_fields=["status", "updated_at"])


def _handle_installation(payload: dict) -> None:
    action = payload.get("action")
    install = payload.get("installation") or {}
    install_id = install.get("id")
    if install_id is None:
        return
    if action in ("deleted", "suspend"):
        GithubInstallation.objects.filter(installation_id=install_id).update(is_active=False)
    elif action == "unsuspend":
        GithubInstallation.objects.filter(installation_id=install_id).update(is_active=True)


def _trigger_recrawl(job: GithubFixJob) -> None:
    """Re-run the analyzer for this site after a merge, then verify the fixed tasks
    against the live page. (No score_after: the GEO score is retired.)

    Runs in its own thread so the webhook returns immediately; best-effort
    throughout — a missing/renamed analyzer entrypoint never breaks the webhook.
    """
    import threading  # noqa: PLC0415

    job_id = job.id
    run_id = job.analysis_run_id
    finding_codes = list(job.finding_codes or [])

    # Snapshot the tasks to verify BEFORE re-analysis: run_single_page_analysis
    # bulk-recreates recommendations and can null the task→recommendation link.
    from apps.analyzer.task_verify import action_targets_for_findings  # noqa: PLC0415

    targets = action_targets_for_findings(run_id, finding_codes)

    def _work() -> None:
        from django.db import close_old_connections  # noqa: PLC0415

        try:
            from apps.analyzer.tasks import run_single_page_analysis  # noqa: PLC0415

            close_old_connections()
            # Run synchronously here (not start_analysis_task, which detaches a
            # thread) so we know when it finishes and can verify the tasks.
            run_single_page_analysis(run_id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Re-crawl failed for job %s: %s", job_id, exc)
            return

        try:
            from apps.analyzer.models import AnalysisRun  # noqa: PLC0415

            close_old_connections()
            run = AnalysisRun.objects.filter(pk=run_id).first()

            # Best-effort: confirm the fixed tasks against the live page. A merge
            # may not be deployed yet, in which case this fails and the daily
            # recheck job (which runs after deploys) is the reliable net.
            if run and targets:
                from apps.analyzer.task_verify import verify_captured_targets  # noqa: PLC0415

                close_old_connections()
                verify_captured_targets(run.url, targets)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Post-merge task verify failed for job %s: %s", job_id, exc)

    threading.Thread(target=_work, daemon=True).start()
