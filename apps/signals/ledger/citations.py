"""The "Cited" stage: which AI engines cited the exact page an action produced, for
which tracked prompts, and when.

Only exact pages count. A satellite article or guest post has its own URL, so a
citation of that URL after it went live is the action's own result. A fix on the
brand's site usually targets the whole domain, and a citation of the domain cannot
be pinned on one fix, so those actions get no citation here rather than a guess.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from urllib.parse import urlparse

from apps.analyzer.models import PromptCitation, PromptResult

from .types import LedgerAction, host_of

MAX_PROMPTS = 10
_ENGINES = dict(PromptResult.Engine.choices)


def page_key(url: str) -> str:
    """A URL compared as a page: host without "www.", path without a trailing slash,
    no scheme, query or fragment (tracking tags must not stop a match)."""
    parts = urlparse(url or "")
    host = host_of(url)
    return f"{host}{parts.path.rstrip('/')}" if host else ""


@dataclass
class Citations:
    """Every citation of one action's page after it went live."""

    first_at: datetime
    engines: list[str] = field(default_factory=list)
    # (prompt text, engine label, when), newest first, capped.
    prompts: list[tuple[str, str, datetime]] = field(default_factory=list)

    @property
    def detail(self) -> str:
        n = len({p for p, _, _ in self.prompts})
        return f"{', '.join(self.engines)} · {n} prompt{'s' if n != 1 else ''}"


def _citable(actions: list[LedgerAction]) -> dict[str, list[LedgerAction]]:
    """Page key -> the live actions that produced that page."""
    pages: dict[str, list[LedgerAction]] = {}
    for a in actions:
        key = page_key(a.evidence_url) if a.placed_on and a.live_at else ""
        if key:
            pages.setdefault(key, []).append(a)
    return pages


def _rows(org, hosts: set[str], since: datetime):
    """Citations from this org's tracked prompts on those hosts, in one query."""
    return (
        PromptCitation.objects.filter(
            prompt_result__prompt_track__analysis_run__organization=org,
            prompt_result__prompt_track__deleted_at__isnull=True,
            domain__in=hosts | {f"www.{h}" for h in hosts},
            prompt_result__checked_at__gte=since,
        )
        .values_list(
            "url",
            "prompt_result__engine",
            "prompt_result__checked_at",
            "prompt_result__prompt_track__prompt_text",
        )
        .order_by("-prompt_result__checked_at")
    )


def _add(found: Citations | None, engine: str, at: datetime, prompt: str) -> Citations:
    label = _ENGINES.get(engine, engine)
    c = found or Citations(first_at=at)
    c.first_at = min(c.first_at, at)
    if label not in c.engines:
        c.engines.append(label)
    if len(c.prompts) < MAX_PROMPTS and (prompt, label) not in {(p, e) for p, e, _ in c.prompts}:
        c.prompts.append((prompt, label, at))
    return c


def citations_for(org, actions: list[LedgerAction], since: datetime) -> dict[str, Citations]:
    """Action id -> its page's citations after it went live. Actions without an exact
    page, or never cited, are absent."""
    pages = _citable(actions)
    if not pages:
        return {}
    hosts = {key.split("/", 1)[0] for key in pages}
    found: dict[str, Citations] = {}
    for url, engine, at, prompt in _rows(org, hosts, since):
        for action in pages.get(page_key(url), []):
            if action.live_at and at >= action.live_at:
                found[action.id] = _add(found.get(action.id), engine, at, prompt)
    return found
