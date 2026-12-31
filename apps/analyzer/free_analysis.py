"""The Free plan: an unpaid account runs one analysis, on one page, and nothing more.

Everything past that is a paid plan. The results of the free analysis are shown in part, see
`apps.accounts.result_access`. This module answers two questions the analysis flow asks:
may an unpaid account start one more analysis, and how many pages beyond the homepage to crawl.
"""

from __future__ import annotations

from apps.accounts import result_access
from apps.accounts.subscription_utils import SELF_SERVE_ACCOUNT_TYPES, get_account_type

from .models import AnalysisRun

FREE_ANALYSES = 1
PAID_EXTRA_PAGES = 12  # pages crawled beyond the homepage for an account on a plan
FREE_EXTRA_PAGES = 0  # the Free plan analyses the homepage only

FREE_USED_MESSAGE = "You have used your free analysis. Choose a plan to run another."
AGENCY_MESSAGE = "Agency accounts need a plan to run an analysis."


def free_analysis_block(email: str | None, url: str = "") -> str | None:
    """Why this unpaid account may not start an analysis, or None when it may.

    Called only after the paid-plan gate has refused, so the account is unpaid. An analysis that
    failed does not use up the free one.
    """
    normalized = (email or "").strip().lower()
    if not normalized:
        return FREE_USED_MESSAGE
    if get_account_type(normalized) not in SELF_SERVE_ACCOUNT_TYPES:
        return AGENCY_MESSAGE
    used = (
        AnalysisRun.objects.filter(email__iexact=normalized).exclude(status=AnalysisRun.Status.FAILED).count()
    )
    return FREE_USED_MESSAGE if used >= FREE_ANALYSES else None


def _owner_email(run: AnalysisRun) -> str:
    organization = run.organization
    return ((organization.owner_email if organization else run.email) or "").strip().lower()


def extra_pages_to_crawl(run: AnalysisRun) -> int:
    """Pages to crawl beyond the homepage: the full budget on a plan, none on the Free plan."""
    if result_access.has_full_access(_owner_email(run)):
        return PAID_EXTRA_PAGES
    return FREE_EXTRA_PAGES
