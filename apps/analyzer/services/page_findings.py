"""Open Actions that the site analysis found on one page of the brand's site.

The Page Enhancer shows them above the page's sections and hands them to the
writer, so one rewrite fixes both the AI-prompt gaps and these findings.
"""

from __future__ import annotations

from urllib.parse import urlparse

from ..models import AnalysisRun, UserAction

MAX_FINDINGS = 6
_OPEN = (UserAction.ActionStatus.PENDING, UserAction.ActionStatus.IN_PROGRESS)


def same_page(a: str, b: str) -> bool:
    """True when two URLs are the same page (scheme, www, case, query and trailing slash ignored)."""
    return _key(a) == _key(b) and bool(_key(a))


def _key(url: str) -> str:
    parsed = urlparse(str(url or "").strip())
    host = (parsed.hostname or "").lower().removeprefix("www.")
    if not host:
        return ""
    return f"{host}{parsed.path.rstrip('/') or ''}"


def _pages(rec) -> list[str]:
    pages = rec.affected_pages if isinstance(rec.affected_pages, list) else []
    return [p.get("url") if isinstance(p, dict) else p for p in pages if p]


def page_findings(run: AnalysisRun, url: str) -> list[dict]:
    """The run's open actions whose finding was seen on ``url``, most important first."""
    actions = (
        UserAction.objects.filter(analysis_run=run, status__in=_OPEN, recommendation__isnull=False)
        .select_related("recommendation")
        .order_by("recommendation__daily_priority_rank", "id")
    )
    found = []
    for action in actions:
        if any(isinstance(p, str) and same_page(p, url) for p in _pages(action.recommendation)):
            found.append(
                {
                    "action_id": action.id,
                    "title": action.title[:200],
                    "description": " ".join((action.description or "").split())[:400],
                }
            )
        if len(found) >= MAX_FINDINGS:
            break
    return found
