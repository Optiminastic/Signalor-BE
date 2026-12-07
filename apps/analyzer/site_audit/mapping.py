"""Site Audit result -> signalor.ai's records. Pure: no database, no network.

The Site Audit service returns one job snapshot (every engine's results plus `overview`,
computed with signalor.ai's own formulas). This module turns it into what an analysis
run stores: the score, Competitor rows, Recommendation rows (which action_sync turns into
actions, and the plan reads), and the Overview JSON.

See docs/site-audit/PLAN.md.
"""

from __future__ import annotations

import hashlib
import re
from urllib.parse import urlparse

FINDING_PREFIX = "sa:"  # keeps Site Audit findings apart from the analyzer's rule codes
FINDING_CODE_MAX = 80  # Recommendation.finding_code max_length
TITLE_MAX = 255
DESCRIPTION_MAX = 600
ACTION_MAX = 1200
MAX_PAGES_KEPT = 25  # affected pages stored per finding
REFUSED_STATUSES = {406, 429, 999}

# Plan: critical -> high, warning -> medium, notice -> low.
PRIORITY = {"critical": "high", "error": "high", "warning": "medium", "notice": "low", "info": "low"}
EFFORT = {
    "high": {"difficulty": "medium", "minutes": 25, "xp": 60},
    "medium": {"difficulty": "easy", "minutes": 15, "xp": 40},
    "low": {"difficulty": "easy", "minutes": 10, "xp": 20},
}
RATIONALE = {
    "content": "Makes the page directly answerable, so AI engines can extract and quote it.",
    "schema": "Gives engines machine-readable facts about the page, which raises citation odds.",
    "eeat": "Strengthens the trust signals engines weigh before citing a source.",
    "technical": "Removes crawl and rendering barriers that stop engines reading the page at all.",
    "entity": "Helps engines recognise the brand as a known entity they can name.",
    "ai_visibility": "Raises the chance AI answers name and cite the brand.",
}
# CodoSEO check category -> pillar.
CODOSEO_PILLAR = {"OnPage": "content", "Content": "content", "Schema": "schema", "Social": "entity"}
# GEO Optimizer recommendation category -> pillar.
GEO_PILLAR = {
    "schema": "schema",
    "brand_entity": "entity",
    "ai_discovery": "technical",
    "google_ai": "content",
    "other": "content",
}
LIBRECRAWL_CONTENT_WORDS = ("title", "meta", "description", "h1", "heading", "content", "word", "duplicate")
LIBRECRAWL_SCHEMA_WORDS = ("schema", "structured data", "json-ld")
ENGINE_LABEL = {
    "codoseo": "CodoSEO",
    "siteone": "SiteOne",
    "librecrawl": "LibreCrawl",
    "lighthouse": "Lighthouse",
    "geo": "GEO Optimizer",
}


def _slug(text: str) -> str:
    """A stable id from a finding's text: digits dropped, so "537 skipped URLs" stays one finding."""
    words = re.sub(r"[^a-z]+", "-", re.sub(r"\d+", "", text.lower())).strip("-")
    return words[:40].strip("-") or hashlib.sha1(text.encode()).hexdigest()[:10]


def _code(engine: str, key: str) -> str:
    code = f"{FINDING_PREFIX}{engine}:{key}"
    if len(code) <= FINDING_CODE_MAX:
        return code
    return f"{FINDING_PREFIX}{engine}:{hashlib.sha1(key.encode()).hexdigest()[:16]}"


def _rec(
    *, engine: str, key: str, severity: str, pillar: str, title: str, detail: str, fix: str, pages: list[str]
) -> dict:
    """One Recommendation's fields, in the same shape the analyzer pipeline persists."""
    priority = PRIORITY.get(severity, "low")
    effort = EFFORT[priority]
    label = ENGINE_LABEL[engine]
    return {
        "finding_code": _code(engine, key),
        "pillar": pillar,
        "category": pillar,
        "priority": priority,
        "title": title[:TITLE_MAX],
        "description": (detail or f"{label} reported this on {len(pages) or 'the'} page(s).")[
            :DESCRIPTION_MAX
        ],
        "action": (fix or f"Fix: {title}")[:ACTION_MAX],
        "why": RATIONALE[pillar],
        "difficulty": effort["difficulty"],
        "estimated_minutes": effort["minutes"],
        "xp_reward": effort["xp"],
        "source": "analyzer",
        "affected_pages": pages[:MAX_PAGES_KEPT],
        "evidence": {"engine": label, "severity": severity, "pages": len(pages)},
    }


# ── Findings per engine ────────────────────────────────────────────────────


def _codoseo(part: dict) -> list[dict]:
    checks = part.get("checks") or {}
    pages_by_check: dict[str, list[str]] = {}
    for page in part.get("pages") or []:
        for check_id in page.get("issues") or []:
            pages_by_check.setdefault(check_id, []).append(page["url"])
    out = []
    for check_id, pages in pages_by_check.items():
        c = checks.get(check_id) or {}
        title = c.get("title") or check_id
        out.append(
            _rec(
                engine="codoseo",
                key=check_id,
                severity=c.get("severity", "notice"),
                pillar=CODOSEO_PILLAR.get(c.get("category", ""), "technical"),
                title=title,
                detail=f"{title} on {len(pages)} page(s).",
                fix="",
                pages=pages,
            )
        )
    return out


def _siteone(part: dict) -> list[dict]:
    out = []
    for f in part.get("findings") or []:
        severity = str(f.get("status", "")).lower()
        if severity not in ("critical", "warning", "notice"):
            continue  # OK / INFO are not problems
        text = f.get("text") or ""
        out.append(
            _rec(
                engine="siteone",
                key=f"{f.get('aplCode', '')}-{_slug(text)}",
                severity=severity,
                pillar="technical",
                title=text,
                detail=text,
                fix="",
                pages=[],
            )
        )
    return out


def _librecrawl_pillar(issue: str) -> str:
    low = issue.lower()
    if any(w in low for w in LIBRECRAWL_SCHEMA_WORDS):
        return "schema"
    return "content" if any(w in low for w in LIBRECRAWL_CONTENT_WORDS) else "technical"


def _librecrawl(part: dict) -> list[dict]:
    out = []
    for g in part.get("issues") or []:
        pages = g.get("pages") or []
        if pages and g.get("refused", 0) >= len(pages):
            continue  # every page was refused by the server (rate limit / bot block), not a real issue
        issue = g.get("issue") or ""
        out.append(
            _rec(
                engine="librecrawl",
                key=_slug(issue),
                severity=g.get("type", "notice"),
                pillar=_librecrawl_pillar(issue),
                title=issue,
                detail="; ".join(g.get("examples") or [])[:DESCRIPTION_MAX],
                fix="",
                pages=pages,
            )
        )
    return out


def _lighthouse(part: dict) -> list[dict]:
    return [
        _rec(
            engine="lighthouse",
            key=a["id"],
            severity="warning",
            pillar="technical",
            title=a.get("title", a["id"]),
            detail="; ".join(a.get("examples") or []),
            fix=a.get("fix", ""),
            pages=a.get("pages") or [],
        )
        for a in part.get("failed") or []
    ]


def _geo(part: dict) -> list[dict]:
    report = part.get("report") or {}
    out = []
    for category, items in (report.get("recommendations_by_category") or {}).items():
        for text in items or []:
            title = re.sub(r"\s+[-—–]\s+https?://\S+$", "", str(text)).strip()  # drop trailing doc link
            out.append(
                _rec(
                    engine="geo",
                    key=_slug(title),
                    severity="warning",
                    pillar=GEO_PILLAR.get(category, "content"),
                    title=title,
                    detail=str(text),
                    fix=title,
                    pages=[report.get("url", "")] if report.get("url") else [],
                )
            )
    return out


ENGINE_FINDINGS = {
    "codoseo": _codoseo,
    "siteone": _siteone,
    "librecrawl": _librecrawl,
    "lighthouse": _lighthouse,
    "geo": _geo,
}


def recommendations(job: dict) -> list[dict]:
    """Every finding from every engine that finished, one Recommendation each, no duplicate codes."""
    seen: set[str] = set()
    out = []
    for engine, findings in ENGINE_FINDINGS.items():
        part = job.get(engine) or {}
        if part.get("status") != "done":
            continue
        for rec in findings(part):
            if rec["finding_code"] not in seen:
                seen.add(rec["finding_code"])
                out.append(rec)
    return out


# ── Competitors, score, Overview ───────────────────────────────────────────


def _brand_key(name: str) -> str:
    key = re.sub(r"[^a-z0-9]", "", name.lower())
    return key[:-2] if key.endswith("ai") and len(key) > 4 else key


def competitors(job: dict) -> list[dict]:
    """The brands AI names most (the Overview leaderboard, minus the brand itself).

    The URL is the brand's domain as the Site Audit reported it; for runs made before it
    reported domains, the cited site whose name matches the brand; else empty.
    """
    ov = job.get("overview") or {}
    sites = [s["domain"] for s in (ov.get("citations") or {}).get("sources") or []]
    out = []
    for p in ov.get("leaderboard") or []:
        if p.get("is_you"):
            continue
        key = _brand_key(p["name"])
        site = p.get("domain") or next((d for d in sites if _brand_key(d.split(".")[0]) == key), "")
        out.append(
            {
                "name": p["name"][:255],
                "url": f"https://{site}" if site else "",
                "visibility": p.get("visibility"),
            }
        )
    return out


# Prompt Rank intent -> PromptTrack.SearchIntent. Buyer prompts never name the brand.
TRANSACTIONAL_INTENT_WORDS = ("best", "top", "compar", "budget", "price", "cost", "local", "vs")
GOOGLE_ENGINE = "google"


def _intent(raw: str) -> str:
    low = (raw or "").lower()
    return "transactional" if any(w in low for w in TRANSACTIONAL_INTENT_WORDS) else "informational"


def _google_answer(searches: list[dict]) -> dict | None:
    """Google as one more engine: names the brand when a fan-out search has the site in the top 10."""
    if not searches:
        return None
    hits = [g["position"] for g in searches if g.get("position")]
    lines = [
        f"{g.get('query', '')}: {'#' + str(g['position']) if g.get('position') else 'not in top 10'}"
        for g in searches
    ]
    return {
        "engine": GOOGLE_ENGINE,
        "text": "\n".join(lines),
        "position": min(hits) if hits else None,
        "sources": [],
    }


def prompt_answers(job: dict) -> list[dict]:
    """Every Prompt Rank prompt with each engine's answer, ready for PromptTrack / PromptResult rows."""
    result = (job.get("prompts") or {}).get("result") or {}
    out = []
    for p in result.get("prompts") or []:
        answers = [
            {
                "engine": engine.lower(),
                "text": a.get("excerpt") or "",
                "position": a.get("position"),
                "sources": [u for u in a.get("sources") or [] if isinstance(u, str)],
            }
            for engine, a in (p.get("answers") or {}).items()
            if not a.get("error")
        ]
        google = _google_answer(p.get("google") or [])
        if google:
            answers.append(google)
        if p.get("prompt") and answers:
            out.append({"prompt": p["prompt"], "intent": _intent(p.get("intent", "")), "answers": answers})
    return out


def overview(job: dict) -> dict:
    """What the Overview page shows, plus each engine's status (no raw tool output)."""
    return {
        **(job.get("overview") or {}),
        "engines_status": {
            n: {"status": (job.get(n) or {}).get("status"), "error": (job.get(n) or {}).get("error")}
            for n in job.get("engines") or []
        },
        "elapsed": job.get("elapsed"),
    }


# Per-page fields the Site audit tab shows (CodoSEO's own names).
CODOSEO_PAGE_FIELDS = (
    "url", "status", "error", "indexability", "content_type", "depth", "in_sitemap", "response_ms",
    "size_bytes", "inlinks", "redirect_target", "title", "meta_description", "h1", "canonical",
    "word_count", "issues",
)  # fmt: skip
CODOSEO_REPORT_FIELDS = ("health_score", "checks_passed", "checks_total")


def codoseo_detail(job: dict) -> dict | None:
    """CodoSEO's crawl for the Website > Site audit tab: score, its checks and every page."""
    part = job.get("codoseo") or {}
    if part.get("status") != "done":
        return None
    report = part.get("report") or {}
    checks = {
        cid: {k: c.get(k) for k in ("title", "severity", "category")}
        for cid, c in (part.get("checks") or {}).items()
    }
    return {
        "report": {k: report.get(k) for k in CODOSEO_REPORT_FIELDS},
        "checks": checks,
        "pages": [{k: p.get(k) for k in CODOSEO_PAGE_FIELDS} for p in part.get("pages") or []],
    }


# GEO Optimizer score parts, in the order the AI readiness card shows them.
GEO_PARTS = (
    "robots",
    "llms",
    "schema",
    "meta",
    "content",
    "signals",
    "ai_discovery",
    "brand_entity",
    "google_ai",
)
GEO_MAX_RECOMMENDATIONS = 10
ROBOTS_BOT_LISTS = ("bots_allowed", "bots_blocked", "bots_partial", "bots_missing")


def _geo_bots(report: dict) -> list[dict]:
    """Each AI crawler fetched live as itself: HTTP status, blocked, bot challenge."""
    return [
        {
            "bot": b.get("bot"),
            "status": b.get("status"),
            "blocked": bool(b.get("blocked")),
            "challenge": bool(b.get("challenge_detected")),
        }
        for b in (report.get("cdn_check") or {}).get("bot_results") or []
        if b.get("bot")
    ]


def _geo_llms(report: dict) -> dict:
    d = ((report.get("checks") or {}).get("llms_txt") or {}).get("details") or {}
    return {
        k: d.get(k)
        for k in ("found", "sections_count", "links_count", "word_count", "has_full", "validation_warnings")
    }


def geo_detail(job: dict) -> dict | None:
    """GEO Optimizer's AI readiness for Website > Crawlers: score, parts, AI crawlers, llms.txt, fixes."""
    part = job.get("geo") or {}
    report = part.get("report") or {}
    if part.get("status") != "done" or not report:
        return None
    breakdown, maxes = report.get("score_breakdown") or {}, report.get("score_max") or {}
    robots = ((report.get("checks") or {}).get("robots_txt") or {}).get("details") or {}
    return {
        "score": report.get("score"),
        "band": report.get("band"),
        "url": report.get("url"),
        "parts": [
            {"key": k, "points": max(0, breakdown.get(k) or 0), "max": maxes[k]}
            for k in GEO_PARTS
            if maxes.get(k)
        ],
        "bots": _geo_bots(report),
        "robots": {k: list(robots.get(k) or []) for k in ROBOTS_BOT_LISTS}
        | {"found": bool(robots.get("found"))},
        "llms_txt": _geo_llms(report),
        "recommendations": [str(r) for r in (report.get("recommendations") or [])[:GEO_MAX_RECOMMENDATIONS]],
    }


def details(job: dict) -> dict:
    """Engine results the tabs show in full; kept apart from the Overview so its polling stays small."""
    return {"codoseo": codoseo_detail(job), "geo": geo_detail(job)}


def progress(job: dict) -> tuple[int, str]:
    """Run progress (0-100) and the phase line, e.g. "Running Lighthouse, Prompts"."""
    running = [
        ENGINE_LABEL.get(n, "Prompts")
        for n in job.get("engines") or []
        if (job.get(n) or {}).get("status") == "running"
    ]
    return int(job.get("percent") or 0), (f"Running {', '.join(running)}" if running else "Finishing")


def host(url: str) -> str:
    h = (urlparse(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h
