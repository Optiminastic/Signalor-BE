"""The only code that talks to the Site Audit service (docs/site-audit/PLAN.md).

Settings: SITE_AUDIT_URL (e.g. http://site-audit:8040) and SITE_AUDIT_TOKEN.
"""

from __future__ import annotations

import time
from dataclasses import dataclass

import requests
from django.conf import settings

REQUEST_TIMEOUT_SEC = 30
PAGE_HTML_TIMEOUT_SEC = 75  # the service gives SiteOne 60 s for one page
POLL_SEC = 3
RUN_DEADLINE_SEC = 600  # an audit is ~2 minutes; past this something is stuck
BUSY_RETRY_LIMIT = 40  # x Retry-After (30 s) = 20 minutes waiting for a free slot
DEFAULT_MAX_PAGES = 100
DEFAULT_PROMPTS = 6


class SiteAuditError(RuntimeError):
    """The service refused, failed or did not finish in time."""


@dataclass(frozen=True)
class SiteAuditClient:
    base_url: str
    token: str

    @classmethod
    def from_settings(cls) -> SiteAuditClient:
        url = getattr(settings, "SITE_AUDIT_URL", "")
        if not url:
            raise SiteAuditError("SITE_AUDIT_URL is not set")
        return cls(base_url=url.rstrip("/"), token=getattr(settings, "SITE_AUDIT_TOKEN", ""))

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"} if self.token else {}

    def start(
        self,
        url: str,
        *,
        max_pages: int = DEFAULT_MAX_PAGES,
        prompts: int = DEFAULT_PROMPTS,
        custom_prompts: list[str] | None = None,
        previous_job: str = "",
    ) -> str:
        """Start an audit; waits for a free slot when the service is busy (429). Returns the job id.
        ``custom_prompts`` (the user's own, from onboarding) are asked instead of generated ones.
        ``previous_job`` is the brand's previous audit, the only one its changes compare with."""
        body = {
            "url": url,
            "max_pages": max_pages,
            "prompts": prompts,
            "custom_prompts": custom_prompts or [],
            "previous_job": previous_job,
        }
        for _ in range(BUSY_RETRY_LIMIT):
            resp = requests.post(
                f"{self.base_url}/api/start", json=body, headers=self._headers(), timeout=REQUEST_TIMEOUT_SEC
            )
            if resp.status_code == 429:
                time.sleep(int(resp.headers.get("Retry-After", "30")))
                continue
            if resp.status_code != 200:
                raise SiteAuditError(f"Site Audit refused to start ({resp.status_code}): {resp.text[:200]}")
            return resp.json()["id"]
        raise SiteAuditError("Site Audit stayed busy; no free slot to start the audit")

    def page_html(self, url: str) -> str:
        """One page's content as the audit crawler (SiteOne) reads it, scripts and styles removed."""
        try:
            resp = requests.post(
                f"{self.base_url}/api/page-html",
                json={"url": url},
                headers=self._headers(),
                timeout=PAGE_HTML_TIMEOUT_SEC,
            )
        except requests.RequestException as exc:
            raise SiteAuditError("Site Audit could not be reached") from exc
        if resp.status_code != 200:
            raise SiteAuditError(f"Site Audit could not read the page ({resp.status_code})")
        return resp.json().get("html") or ""

    def job(self, job_id: str) -> dict:
        resp = requests.get(
            f"{self.base_url}/api/job/{job_id}", headers=self._headers(), timeout=REQUEST_TIMEOUT_SEC
        )
        if resp.status_code != 200:
            raise SiteAuditError(f"Site Audit job {job_id} unreadable ({resp.status_code})")
        return resp.json()

    def wait(self, job_id: str, on_progress=None) -> dict:
        """Poll until the audit finishes; calls on_progress(snapshot) after each poll."""
        deadline = time.monotonic() + RUN_DEADLINE_SEC
        while time.monotonic() < deadline:
            snap = self.job(job_id)
            if on_progress:
                on_progress(snap)
            if snap.get("finished"):
                return snap
            time.sleep(POLL_SEC)
        raise SiteAuditError(f"Site Audit job {job_id} did not finish within {RUN_DEADLINE_SEC} s")
