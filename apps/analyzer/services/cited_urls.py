"""Cited URLs: every page the brand's tracked AI answers cite, and how that changed.

Uses the same answers as the Overview KPIs (services/prompt_kpis.py): the brand's
live prompts, AI engines only (no Google search rows), non-empty answers, inside the
period. Each page is compared with the previous period of the same length.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..models import AnalysisRun, PromptCitation, PromptResult
from .answer_metrics import norm_domain
from .prompt_kpis import NON_AI_ENGINES, Window

MAX_ROWS = 500
SAMPLE_PROMPTS = 3
TRACKING_PREFIXES = ("utm_",)


def page_key(url: str) -> str:
    """One key per page: no fragment, tracking parameters, trailing slash or www."""
    parts = urlsplit((url or "").strip())
    host = parts.netloc.lower().removeprefix("www.")
    return urlunsplit((parts.scheme.lower(), host, *_path_and_query(parts)))


def display_url(url: str) -> str:
    """The link to show: the cited URL without its fragment and tracking parameters."""
    parts = urlsplit((url or "").strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), *_path_and_query(parts)))


def _path_and_query(parts) -> tuple[str, str, str]:
    query = [(k, v) for k, v in parse_qsl(parts.query) if not k.lower().startswith(TRACKING_PREFIXES)]
    return parts.path.rstrip("/") or "/", urlencode(query), ""


@dataclass
class _Page:
    url: str
    domain: str
    title: str = ""
    owned: bool = False
    competitor: bool = False
    now: int = 0
    before: int = 0
    answers: set[int] = field(default_factory=set)
    engines_now: set[str] = field(default_factory=set)
    engines_before: set[str] = field(default_factory=set)
    prompts_now: list[str] = field(default_factory=list)
    prompts_before: list[str] = field(default_factory=list)

    @property
    def kind(self) -> str:
        if self.owned:
            return "owned"
        return "competitor" if self.competitor else "third_party"


def _status(now: int, before: int, compared: bool) -> str | None:
    if not compared:
        return None
    if before == 0:
        return "new"
    if now == 0:
        return "lost"
    if now == before:
        return "steady"
    return "increased" if now > before else "decreased"


def _answers(run: AnalysisRun, start, end):
    return (
        PromptResult.objects.filter(
            prompt_track__analysis_run=run,
            prompt_track__deleted_at__isnull=True,
            checked_at__gte=start,
            checked_at__lt=end,
        )
        .exclude(response_text="")
        .exclude(engine__in=NON_AI_ENGINES)
    )


def _add(page: _Page, row: dict, in_window: bool) -> None:
    page.title = page.title or row["title"]
    page.owned = page.owned or row["is_brand"]
    page.competitor = page.competitor or row["is_competitor"]
    prompt = row["prompt_result__prompt_track__prompt_text"]
    engine = row["prompt_result__engine"]
    if in_window:
        page.now += 1
        page.answers.add(row["prompt_result_id"])
        page.engines_now.add(engine)
        prompts = page.prompts_now
    else:
        page.before += 1
        page.engines_before.add(engine)
        prompts = page.prompts_before
    if prompt not in prompts and len(prompts) < SAMPLE_PROMPTS:
        prompts.append(prompt)


def _pages(run: AnalysisRun, window: Window) -> dict[str, _Page]:
    previous = window.previous()
    rows = (
        PromptCitation.objects.filter(prompt_result__in=_answers(run, previous.start, window.end))
        .exclude(domain="")
        .values(
            "url",
            "domain",
            "title",
            "is_brand",
            "is_competitor",
            "prompt_result_id",
            "prompt_result__engine",
            "prompt_result__checked_at",
            "prompt_result__prompt_track__prompt_text",
        )
        .order_by("prompt_result__checked_at", "id")
    )
    pages: dict[str, _Page] = {}
    for row in rows:
        key = page_key(row["url"])
        page = pages.setdefault(key, _Page(url=display_url(row["url"]), domain=norm_domain(row["domain"])))
        _add(page, row, row["prompt_result__checked_at"] >= window.start)
    return pages


def _row(page: _Page, compared: bool) -> dict:
    lost = page.now == 0
    return {
        "url": page.url,
        "domain": page.domain,
        "title": page.title,
        "kind": page.kind,
        "citations": page.now,
        "previous": page.before,
        "answers": len(page.answers),
        "status": _status(page.now, page.before, compared),
        "engines": sorted(page.engines_before if lost else page.engines_now),
        "prompts": page.prompts_before if lost else page.prompts_now,
    }


def _summary(current: list[_Page]) -> dict:
    """Citations and cited pages in the period, in total and by whose page it is."""
    citations: dict[str, int] = defaultdict(int)
    pages: dict[str, int] = defaultdict(int)
    for page in current:
        citations[page.kind] += page.now
        pages[page.kind] += 1
    kinds = ("owned", "competitor", "third_party")
    return {
        "citations": sum(p.now for p in current),
        **{kind: citations[kind] for kind in kinds},
        "pages": {kind: pages[kind] for kind in kinds},
        "urls": len(current),
        "domains": len({p.domain for p in current}),
    }


def cited_urls(run: AnalysisRun, window: Window) -> dict:
    """Pages cited in the period, most cited first, then pages that stopped being cited."""
    previous = window.previous()
    compared = _answers(run, previous.start, previous.end).exists()
    pages = list(_pages(run, window).values())
    current = [p for p in pages if p.now]
    ordered = sorted(pages, key=lambda p: (p.now == 0, -p.now, -p.before, p.url))
    return {
        "period": {"start": window.start.isoformat(), "end": window.end.isoformat()},
        "compared": compared,
        "summary": _summary(current),
        # Pages cited now or lost since the previous period; `urls` lists the first MAX_ROWS.
        "total_rows": len(ordered),
        "urls": [_row(p, compared) for p in ordered[:MAX_ROWS]],
    }
