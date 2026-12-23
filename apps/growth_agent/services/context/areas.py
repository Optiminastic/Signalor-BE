"""
The dashboard areas the agent can read, in one table.

Adding an area is one entry here plus its source module: the ``read_dashboard``
tool, the snapshot and the "where things are" text all read this table.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from .scope import BrandScope, Query
from .sources import (
    analytics,
    backlinks,
    competitors,
    content,
    crawlers,
    prompts,
    recommendations,
    reviews,
    shopping,
    site_audit,
    tasks,
    visibility,
)


@dataclass(frozen=True)
class Area:
    key: str
    title: str
    where: str  # how the owner gets there in the dashboard
    covers: str  # one line: what a read returns
    summary: Callable[[BrandScope], dict | str]  # a string when the area has nothing yet
    detail: Callable[[BrandScope, Query], dict]
    # Analytics comes from the connected tools, so it works before the first analysis.
    needs_analysis: bool = True
    # What ``focus`` narrows, for the tool description; "" when it has no effect.
    focus_hint: str = ""
    # Dashboard path segments that show this area ("overview" is the brand's home page).
    pages: tuple[str, ...] = ()
    # Turns the id in a page's URL into this area's ``focus``, or "" when it is not this brand's.
    item_focus: Callable[[BrandScope, int], str] | None = None


AREAS: tuple[Area, ...] = (
    Area(
        key="visibility",
        pages=("overview", "visibility", "insights", "geo", "pillars"),
        title="AI visibility",
        where="Overview, and Signals > Visibility",
        covers="AI visibility, share of voice, citation share and sentiment over the last 30 days with "
        "the change vs the 30 days before, AI-referred sessions, and the Signalor score with its inputs",
        summary=visibility.summary,
        detail=visibility.detail,
    ),
    Area(
        key="prompts",
        pages=("prompt-tracker",),
        item_focus=prompts.item_focus,
        title="Prompt Tracker",
        where="Signals > Prompt Tracker",
        covers="every tracked prompt: share of answers naming the brand, which AI engines name it and "
        "which don't, the other sites cited; one prompt also returns its latest answers",
        summary=prompts.summary,
        detail=prompts.detail,
        focus_hint="words in the prompt, or a prompt_id for one prompt's answers",
    ),
    Area(
        key="competitors",
        pages=("competitors",),
        item_focus=competitors.item_focus,
        title="Competitors",
        where="Signals > Competitors",
        covers="the AI visibility leaderboard (the brand vs each competitor) and each competitor's "
        "site, positioning and market",
        summary=competitors.summary,
        detail=competitors.detail,
        focus_hint="a competitor's name",
    ),
    Area(
        key="recommendations",
        pages=("recommendations",),
        title="Recommendations",
        where="Actions (each recommendation is a task there)",
        covers="what the latest analysis found: title, pillar, priority, why it matters, what to do, "
        "effort and the pages affected",
        summary=recommendations.summary,
        detail=recommendations.detail,
        focus_hint="a pillar, a priority (critical, high, medium, low) or words in the title",
    ),
    Area(
        key="tasks",
        pages=("actions", "tasks"),
        title="Actions",
        where="Actions",
        covers="the brand's open site tasks in page order, with status, priority and effort, and how "
        "many are done. These are the owner's own tasks, separate from the agent's month plan",
        summary=tasks.summary,
        detail=tasks.detail,
        focus_hint="words in the title, or a status (pending, in_progress)",
    ),
    Area(
        key="analytics",
        pages=("analytics",),
        title="Analytics",
        where="Overview (connect Google Analytics and Search Console on Integrations)",
        covers="Google Analytics sessions, organic share, top pages and traffic sources; Search Console "
        "clicks, impressions, average position, top queries and indexed pages; AI-referred sessions",
        summary=analytics.summary,
        detail=analytics.detail,
        needs_analysis=False,
    ),
    Area(
        key="content",
        pages=("content", "optimisation"),
        title="Content",
        where="Content",
        covers="Content Studio articles (title, status, keyword, schedule, published link), topics "
        "still to write and the prompts each would answer, and the lowest scoring audited pages",
        summary=content.summary,
        detail=content.detail,
        needs_analysis=False,
        focus_hint="words in an article's title or topic",
    ),
    Area(
        key="site_audit",
        pages=("sitemap",),
        title="Site audit",
        where="Signals > Sitemap, and the Passed view on Actions",
        covers="technical checks with pass or fail, the sitemap crawl (pages, indexable, redirects, "
        "failures, AI readiness, speed), the pages needing most work, and schema health",
        summary=site_audit.summary,
        detail=site_audit.detail,
        needs_analysis=False,
        focus_hint="part of a page path, e.g. /blog",
    ),
    Area(
        key="crawlers",
        pages=("crawlers",),
        title="AI crawlers",
        where="Signals > Crawlers",
        covers="visits by AI bots (GPTBot, ClaudeBot, PerplexityBot and others) in the last 30 days, "
        "per bot, and the pages they crawl most",
        summary=crawlers.summary,
        detail=crawlers.detail,
        needs_analysis=False,
    ),
    Area(
        key="backlinks",
        pages=("backlinks",),
        title="Backlinks",
        where="Backlinks",
        covers="referring domains, backlinks and domain rank for the brand and each competitor (stored "
        "figures only), and link opportunities with their status",
        summary=backlinks.summary,
        detail=backlinks.detail,
        focus_hint="an opportunity kind (directory, review, press, forum, resource) or a site name",
    ),
    Area(
        key="reviews",
        title="Reviews",
        where="the Shopping page, Reviews tab",
        covers="the brand's rating, review count, recent average and reply rate on each connected "
        "review site (Google, Trustpilot). No individual reviews",
        summary=reviews.summary,
        detail=reviews.detail,
        needs_analysis=False,
    ),
    Area(
        key="shopping",
        pages=("shopping",),
        title="Shopping",
        where="the Shopping page (stores only)",
        covers="the latest Google Shopping check: products found, rank, price vs the cheapest other "
        "seller, rating and review count",
        summary=shopping.summary,
        detail=shopping.detail,
        needs_analysis=False,
        focus_hint="words in the product search",
    ),
)

_BY_KEY: dict[str, Area] = {area.key: area for area in AREAS}
assert len(_BY_KEY) == len(AREAS), "area keys must be unique"


def get(key: str) -> Area | None:
    return _BY_KEY.get(key)


def keys() -> list[str]:
    return list(_BY_KEY)


_BY_PAGE: dict[str, Area] = {page: area for area in AREAS for page in area.pages}


def for_page(page: str) -> Area | None:
    """The area a dashboard page shows; None for pages the agent has no area for."""
    return _BY_PAGE.get(page.strip().strip("/").lower())
