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
RENDER_TIMEOUT_SEC = 95  # up to a minute in line, then 20 s to render
POLL_SEC = 3
RUN_DEADLINE_SEC = 600  # an audit is ~2 minutes; past this something is stuck
BUSY_RETRY_LIMIT = 40  # x Retry-After (30 s) = 20 minutes waiting for a free slot
DEFAULT_MAX_PAGES = 100
# The crawler reads 3 pages a second, so a crawl past the default size gets this much longer.
EXTRA_SEC_PER_PAGE = 0.5
DEFAULT_PROMPTS = 6


class SiteAuditError(RuntimeError):
    """The service refused, failed or did not finish in time."""


class SiteAuditBlocked(SiteAuditError):
    """The site's bot protection turned the service's browser away."""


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
        market: str = "",
        competitors: list[dict] | None = None,
    ) -> str:
        """Start an audit; waits for a free slot when the service is busy (429). Returns the job id.
        ``custom_prompts`` (the user's own, from onboarding) are asked instead of generated ones.
        ``previous_job`` is the brand's previous audit, the only one its changes compare with.
        ``market`` and ``competitors`` ({name, domain}) are what the owner set: prompts are
        written for that market and only those competitors are measured."""
        body = {
            "url": url,
            "max_pages": max_pages,
            "prompts": prompts,
            "custom_prompts": custom_prompts or [],
            "previous_job": previous_job,
            "market": market,
            "competitors": competitors or [],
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

    def render(self, url: str) -> str:
        """The page's HTML after its scripts ran, from the service's headless Chromium."""
        try:
            resp = requests.post(
                f"{self.base_url}/api/render",
                json={"url": url},
                headers=self._headers(),
                timeout=RENDER_TIMEOUT_SEC,
            )
        except requests.RequestException as exc:
            raise SiteAuditError("Site Audit could not be reached") from exc
        if resp.status_code == 403:
            raise SiteAuditBlocked(url)
        if resp.status_code != 200:
            raise SiteAuditError(_error_text(resp))
        return resp.json().get("html") or ""

    def job(self, job_id: str) -> dict:
        resp = requests.get(
            f"{self.base_url}/api/job/{job_id}", headers=self._headers(), timeout=REQUEST_TIMEOUT_SEC
        )
        if resp.status_code != 200:
            raise SiteAuditError(f"Site Audit job {job_id} unreadable ({resp.status_code})")
        return resp.json()

    def wait(self, job_id: str, on_progress=None, *, max_pages: int = DEFAULT_MAX_PAGES) -> dict:
        """Poll until the audit finishes; calls on_progress(snapshot) after each poll."""
        allowed = run_deadline_sec(max_pages)
        deadline = time.monotonic() + allowed
        while time.monotonic() < deadline:
            snap = self.job(job_id)
            if on_progress:
                on_progress(snap)
            if snap.get("finished"):
                return snap
            time.sleep(POLL_SEC)
        raise SiteAuditError(f"Site Audit job {job_id} did not finish within {allowed} s")


def run_deadline_sec(max_pages: int) -> int:
    """How long an audit of this many pages may take."""
    return RUN_DEADLINE_SEC + int(max(0, max_pages - DEFAULT_MAX_PAGES) * EXTRA_SEC_PER_PAGE)


def _error_text(resp: requests.Response) -> str:
    """The service's own short reason (it never includes page content), else the status."""
    try:
        reason = resp.json().get("error")
    except ValueError:
        reason = None
    return str(reason)[:200] if reason else f"Site Audit could not read the page ({resp.status_code})"


def renderer_configured() -> bool:
    """Whether a Site Audit service is set up to render pages (not in local development)."""
    return bool(getattr(settings, "SITE_AUDIT_URL", ""))
