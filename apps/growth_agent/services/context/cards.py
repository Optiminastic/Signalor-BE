"""
Cards for the chat: a compact, display-ready view of what ``read_dashboard`` returned.

The model reads the full result; the owner sees a card under the reply built from
the same data, so the figures on screen are exactly the ones the agent was given.
Two shapes cover every area:

- ``metrics``: up to four tiles, each a label, a value, a unit and a change;
- ``list``: up to five rows, each a title with an optional meter, value, badge and link.

A builder returns None when the area has nothing worth a card (not connected,
never run, empty list).
"""

from __future__ import annotations

from collections.abc import Callable

MAX_TILES = 4
MAX_ROWS = 5
TITLE_CHARS = 140
PROMPT_LINK = "prompt-tracker?prompt={id}"


def _tile(label: str, value, unit: str = "", change=None) -> dict | None:
    if value is None or isinstance(value, str):
        return None
    return {"label": label, "value": value, "unit": unit, "change": change}


def _metrics(tiles: list[dict | None]) -> dict | None:
    shown = [tile for tile in tiles if tile is not None][:MAX_TILES]
    return {"kind": "metrics", "tiles": shown} if shown else None


def _rows(rows: list[dict], total: int | None = None) -> dict | None:
    if not rows:
        return None
    shown = rows[:MAX_ROWS]
    return {"kind": "list", "rows": shown, "more": max(0, (total or len(rows)) - len(shown))}


def _row(title: str, **extra) -> dict:
    return {"title": str(title)[:TITLE_CHARS], **{k: v for k, v in extra.items() if v not in (None, "")}}


def visibility(data: dict) -> dict | None:
    def kpi(label: str, key: str) -> dict | None:
        entry = data.get(key) or {}
        unit = "%" if entry.get("unit") == "%" else "/100"
        return _tile(label, entry.get("value"), unit, entry.get("change_vs_previous_period"))

    score = (data.get("signalor_score") or {}).get("value")
    return _metrics(
        [
            kpi("AI visibility", "ai_visibility"),
            kpi("Share of voice", "share_of_voice"),
            kpi("Citation share", "citation_share"),
            _tile("Signalor score", score, "/100") or kpi("Sentiment", "sentiment"),
        ]
    )


def _engines_line(prompt: dict) -> str:
    missing = prompt.get("engines_not_naming_brand") or []
    if missing:
        return "Not named by " + ", ".join(missing)
    return "Named by every engine checked" if prompt.get("engines_naming_brand") else "Not checked yet"


def prompts(data: dict) -> dict | None:
    rows = [
        _row(
            p["prompt"],
            subtitle=_engines_line(p),
            pct=p["answers_naming_brand_pct"],
            link=PROMPT_LINK.format(id=p["prompt_id"]),
        )
        for p in data.get("prompts") or []
    ]
    return _rows(rows, data.get("matching_prompts"))


def competitors(data: dict) -> dict | None:
    rows = [
        _row(r["name"], pct=r["ai_visibility_pct"] or 0, highlight=r["is_this_brand"] or None)
        for r in data.get("leaderboard") or []
        if r.get("name")
    ]
    return _rows(rows)


def recommendations(data: dict) -> dict | None:
    rows = [
        _row(
            r["title"],
            subtitle=" · ".join(part for part in (r.get("pillar"), _minutes(r.get("minutes"))) if part),
            badge=r.get("priority"),
        )
        for r in data.get("recommendations") or []
    ]
    return _rows(rows, data.get("matching"))


def _minutes(minutes) -> str:
    return f"{minutes} min" if isinstance(minutes, int) and minutes > 0 else ""


def tasks(data: dict) -> dict | None:
    rows = [
        _row(
            t["title"], subtitle=_minutes(t.get("minutes")), badge=str(t.get("status", "")).replace("_", " ")
        )
        for t in data.get("open_tasks") or []
    ]
    return _rows(rows, data.get("open_matching"))


def analytics(data: dict) -> dict | None:
    ga, gsc = data.get("google_analytics"), data.get("search_console")
    ga = ga if isinstance(ga, dict) else {}
    gsc = gsc if isinstance(gsc, dict) else {}
    return _metrics(
        [
            _tile("Sessions", ga.get("sessions")),
            _tile("Organic sessions", ga.get("organic_sessions")),
            _tile("Search clicks", gsc.get("clicks")),
            _tile("Avg. position", gsc.get("position")),
        ]
    )


def content(data: dict) -> dict | None:
    rows = [
        _row(a["title"], subtitle=a.get("keyword"), badge=a.get("status")) for a in data.get("articles") or []
    ]
    if rows:
        return _rows(rows)
    topics = [
        _row(t["topic"], subtitle=f"Would answer {t['prompts_it_would_answer']} prompts", badge="to write")
        for t in data.get("topics_to_write") or []
    ]
    return _rows(topics)


def site_audit(data: dict) -> dict | None:
    checks = data.get("technical_checks")
    checks = checks if isinstance(checks, list) else []
    sitemap = data.get("sitemap_audit")
    sitemap = sitemap if isinstance(sitemap, dict) else {}
    failed = sum(1 for check in checks if check.get("status") == "failed")
    return _metrics(
        [
            _tile("Checks failed", failed) if checks else None,
            _tile("Checks passed", len(checks) - failed) if checks else None,
            _tile("Pages crawled", sitemap.get("pages")),
            _tile("AI readiness", sitemap.get("avg_ai_readiness_score"), "/100"),
        ]
    )


def crawlers(data: dict) -> dict | None:
    return _rows([_row(b["bot"], value=f"{b['visits']:,} visits") for b in data.get("by_bot") or []])


def backlinks(data: dict) -> dict | None:
    links = (data.get("brand") or {}).get("links")
    links = links if isinstance(links, dict) else {}
    return _metrics(
        [
            _tile("Referring domains", links.get("referring_domains")),
            _tile("Backlinks", links.get("backlinks")),
            _tile("Domain rank", links.get("domain_rank")),
        ]
    )


def reviews(data: dict) -> dict | None:
    rows = [
        _row(
            str(s.get("listing") or s.get("site")),
            subtitle=f"{s['total_reviews']:,} reviews on {str(s.get('site', '')).title()}",
            value=f"{s['rating']:.1f} / 5",
        )
        for s in data.get("sites") or []
        if s.get("rating") is not None and s.get("total_reviews") is not None
    ]
    return _rows(rows)


def shopping(data: dict) -> dict | None:
    return _metrics(
        [
            _tile("Products checked", data.get("products_checked")),
            _tile("Found in Shopping", data.get("found_in_shopping")),
            _tile("Undercut", data.get("undercut_by_another_seller")),
        ]
    )


BUILDERS: dict[str, Callable[[dict], dict | None]] = {
    "visibility": visibility,
    "prompts": prompts,
    "competitors": competitors,
    "recommendations": recommendations,
    "tasks": tasks,
    "analytics": analytics,
    "content": content,
    "site_audit": site_audit,
    "crawlers": crawlers,
    "backlinks": backlinks,
    "reviews": reviews,
    "shopping": shopping,
}
# The dashboard page each area's card links to (reviews live on the Shopping page).
CARD_PAGES: dict[str, str] = {
    "visibility": "visibility",
    "prompts": "prompt-tracker",
    "competitors": "competitors",
    "recommendations": "actions",
    "tasks": "actions",
    "analytics": "",
    "content": "content",
    "site_audit": "sitemap",
    "crawlers": "crawlers",
    "backlinks": "backlinks",
    "reviews": "shopping",
    "shopping": "shopping",
}


def build(area_key: str, title: str, data: dict) -> dict | None:
    """The card for one area's detail result, or None when there is nothing to show."""
    builder = BUILDERS.get(area_key)
    body = builder(data) if builder else None
    if body is None:
        return None
    return {"area": area_key, "title": title, "page": CARD_PAGES.get(area_key, ""), **body}
