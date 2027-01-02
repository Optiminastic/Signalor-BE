"""Cited URLs: every page the brand's tracked AI answers cite, and how that changed.

Uses the same answers as the Overview KPIs (services/prompt_kpis.py): the brand's
live prompts, AI engines only (no Google search rows), the latest non-empty answer per
prompt and engine in the period. So "Your site" here is the Overview's citation share.
Each page is compared with the previous period of the same length.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from ..models import AnalysisRun, PromptCitation, PromptTrack
from .answer_metrics import norm_domain
from .prompt_kpis import Window, latest_answer_ids

MAX_ROWS = 500
SAMPLE_PROMPTS = 3
# "Start here": the buying prompts whose sources matter most, and the pages to look at.
FOCUS_PROMPTS = 5
FOCUS_PAGES = 5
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


def _pages(now: list[int], before: list[int]) -> dict[str, _Page]:
    """Every page cited by the period's answers (``now``) or the previous period's."""
    in_window = set(now)
    rows = (
        PromptCitation.objects.filter(prompt_result_id__in=[*now, *before])
        .exclude(domain="")
        .values(
            "url",
            "domain",
            "title",
            "is_brand",
            "is_competitor",
            "prompt_result_id",
            "prompt_result__engine",
            "prompt_result__prompt_track__prompt_text",
        )
        .order_by("prompt_result__checked_at", "id")
    )
    pages: dict[str, _Page] = {}
    for row in rows:
        key = page_key(row["url"])
        page = pages.setdefault(key, _Page(url=display_url(row["url"]), domain=norm_domain(row["domain"])))
        _add(page, row, row["prompt_result_id"] in in_window)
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


def _is_buying(row: dict) -> bool:
    return (
        row["prompt_result__prompt_track__intent"] == PromptTrack.SearchIntent.TRANSACTIONAL
        or row["prompt_result__prompt_track__prompt_type"] == PromptTrack.PromptSurfaceType.COMPETITIVE
    )


def focus_pages(answer_ids: list[int]) -> dict:
    """The outside pages AI used most for the top buying prompts, one per site, most cited first.

    Top prompts are the ones with the most outside citations: that is where a source decides most.
    """
    rows = (
        PromptCitation.objects.filter(prompt_result_id__in=answer_ids, is_brand=False, is_competitor=False)
        .exclude(domain="")
        .values(
            "url",
            "domain",
            "prompt_result__prompt_track__prompt_text",
            "prompt_result__prompt_track__intent",
            "prompt_result__prompt_track__prompt_type",
        )
    )
    by_prompt: dict[str, list[dict]] = defaultdict(list)
    for row in rows:
        if _is_buying(row):
            by_prompt[row["prompt_result__prompt_track__prompt_text"]].append(row)
    prompts = sorted(by_prompt, key=lambda p: (-len(by_prompt[p]), p))[:FOCUS_PROMPTS]

    hits: dict[str, int] = defaultdict(int)
    shown: dict[str, str] = {}
    for prompt in prompts:
        for row in by_prompt[prompt]:
            key = page_key(row["url"])
            hits[key] += 1
            shown.setdefault(key, display_url(row["url"]))
    urls: list[str] = []
    sites: set[str] = set()
    for key in sorted(hits, key=lambda k: (-hits[k], k)):
        site = norm_domain(urlsplit(key).netloc)
        if site not in sites and len(urls) < FOCUS_PAGES:
            sites.add(site)
            urls.append(shown[key])
    return {"prompts": prompts, "urls": urls}


def site_totals(answer_ids: list[int], domain: str) -> dict:
    """How many different pages of one site the answers cite, and how many times in all."""
    site = norm_domain(domain)
    rows = PromptCitation.objects.filter(prompt_result_id__in=answer_ids, domain__iendswith=site)
    urls = [url for url, dom in rows.values_list("url", "domain") if norm_domain(dom) == site]
    return {"pages": len({page_key(u) for u in urls}), "citations": len(urls)}


def cited_urls(run: AnalysisRun, window: Window) -> dict:
    """Pages cited in the period, most cited first, then pages that stopped being cited."""
    now = latest_answer_ids(run, window)
    before = latest_answer_ids(run, window.previous())
    compared = bool(before)
    pages = list(_pages(now, before).values())
    current = [p for p in pages if p.now]
    ordered = sorted(pages, key=lambda p: (p.now == 0, -p.now, -p.before, p.url))
    return {
        "period": {"start": window.start.isoformat(), "end": window.end.isoformat()},
        "compared": compared,
        "summary": _summary(current),
        "focus": focus_pages(now),
        # Pages cited now or lost since the previous period; `urls` lists the first MAX_ROWS.
        "total_rows": len(ordered),
        "urls": [_row(p, compared) for p in ordered[:MAX_ROWS]],
    }
