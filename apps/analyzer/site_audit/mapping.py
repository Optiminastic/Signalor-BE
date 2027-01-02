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

from apps.analyzer.services.own_brand import brand_key, without_brand
from apps.analyzer.site_audit import page_values, rules, tool_kinds
from apps.analyzer.site_audit.rule import TECHNICAL_DETAIL

FINDING_PREFIX = "sa:"  # keeps Site Audit findings apart from the analyzer's rule codes
FINDING_CODE_MAX = 80  # Recommendation.finding_code max_length
TITLE_MAX = 255
DESCRIPTION_MAX = 600
ACTION_MAX = 1200
MAX_PAGES_KEPT = 1000  # affected pages stored per finding: the largest crawl a plan allows
HTTP_OK = 200
# Statuses that mean "the server refused our crawler", not "the URL is broken".
BOT_REFUSED = {401, 403, 406, 429, 999}

# Engine severity -> priority, for issues the rule catalogue does not know.
PRIORITY = {"critical": "high", "error": "high", "warning": "medium", "notice": "low", "info": "low"}
EFFORT = {
    "high": {"difficulty": "medium", "minutes": 30},
    "medium": {"difficulty": "easy", "minutes": 20},
    "low": {"difficulty": "easy", "minutes": 15},
}
PRIORITY_RANK = {"high": 0, "medium": 1, "low": 2}
RATIONALE = {
    "content": "Makes the page directly answerable, so AI engines can extract and quote it.",
    "schema": "Gives engines machine-readable facts about the page, which raises citation odds.",
    "eeat": "Strengthens the trust signals engines weigh before citing a source.",
    "technical": "Removes crawl and rendering problems that make engines read less of the site.",
    "entity": "Helps engines recognise the brand as a known entity they can name.",
    "ai_visibility": "Raises the chance AI answers name and cite the brand.",
}
GENERIC_FIX = (
    "1. Open the affected pages listed below.\n"
    "2. Find the issue named in the title on each page and correct it in your CMS or code.\n"
    "3. Re-run the analysis to confirm it is gone."
)
# Engines whose unknown issues may still be code changes; SiteOne's are server and site-wide.
CODE_ENGINES = {"codoseo", "librecrawl", "lighthouse", "geo"}

# CodoSEO check category -> pillar (checks the rule catalogue does not cover).
CODOSEO_PILLAR = {"OnPage": "content", "Content": "content", "Schema": "schema", "Social": "entity"}
# CodoSEO checks that do not become actions: its 1 s speed check is replaced by Google's
# bands on its measured response time, and a URL that redirects or names another canonical
# is a normal setup, not a problem (links to redirects are their own check).
CODOSEO_REPLACED = {"slow_response", "redirected", "canonicalised"}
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
LIBRECRAWL_KIND = {
    "Missing Title": "title_missing",
    "Title Too Long": "title_too_long",
    "Title Too Short": "title_too_short",
    "Missing Meta Description": "description_missing",
    "Meta Description Too Long": "description_too_long",
    "Meta Description Too Short": "description_too_short",
    "Duplicate H1": "h1_duplicate",
    "Images Without Alt Text": "images_missing_alt",
    "Broken Internal Links": "links_to_broken",
    "Broken External Links": "external_links_broken",
    "Internal Links to Redirects": "links_to_redirect",
    "Redirect Chain": "redirect_chain",
    "Indexable Page Not in Sitemap": "not_in_sitemap",
    "Missing Canonical URL": "canonical_missing",
    "Noindex Tag Present": "noindex",
    "Thin Content": "thin_content",
    "Duplicate Content Detected": "content_duplicate",
    "Orphan Page (Sitemap Only)": "orphan",
    "No Structured Data": "no_structured_data",
    "Moderate Page Size": "heavy_page",
    "Large Page Size": "heavy_page",
}
# CodoSEO measures these from each page (its H1 list, its response time). LibreCrawl's
# versions were wrong (a first-H1-only check flagged a page with 13 H1s as missing one; a
# 3 s speed bar) and contradicted the Website tab, so they are dropped when CodoSEO ran.
LIBRECRAWL_REPLACED = {"Missing H1 Tag", "Multiple H1 Tags", "Slow Response Time", "Moderate Response Time"}
BROKEN_IMAGE = re.compile(r"^Broken Image \((\d{3})\)$")
STATUS_IN_TEXT = re.compile(r"\((\d{3})\)")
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


def _unique(items: list[str]) -> list[str]:
    return list(dict.fromkeys(i for i in items if i))


# ── A finding, before it becomes a Recommendation ─────────────────────────


def _finding(
    *,
    engine: str,
    key: str,
    kind: str | None = None,
    severity: str = "notice",
    pillar: str = "technical",
    title: str = "",
    examples: list[str] | None = None,
    fix: str = "",
    pages: list[str] | None = None,
) -> dict:
    """One issue as an engine reported it. Known kinds take the catalogue's wording.

    A tool finding with no kind given is matched onto the catalogue by its id or wording
    (tool_kinds); its original text is kept as a technical detail for the developer.
    """
    if kind is None and engine in tool_kinds.TOOL_ENGINES:
        kind = tool_kinds.kind_for(engine, key, title)
        if kind and title:
            examples = [f"{TECHNICAL_DETAIL}{title}", *(examples or [])]
    rule = rules.RULES.get(kind or "")
    return {
        "code": f"{FINDING_PREFIX}{kind}" if rule else _code(engine, key),
        "rule": rule,
        "engine": engine,
        "priority": rule.priority if rule else PRIORITY.get(severity, "low"),
        "pillar": rule.pillar if rule else pillar,
        "title": rule.label if rule else title,
        "source_title": title,
        "fix": fix,
        "pages": _unique(pages or []),
        "examples": _unique(examples or []),
    }


def _merge(into: dict, other: dict) -> None:
    """Two engines reporting the same kind of issue: one finding, pages and examples combined."""
    into["pages"] = _unique(into["pages"] + other["pages"])
    into["examples"] = _unique(into["examples"] + other["examples"])
    if PRIORITY_RANK[other["priority"]] < PRIORITY_RANK[into["priority"]]:
        into["priority"] = other["priority"]


def _description(f: dict) -> str:
    """'Found on N pages.' and then whole example lines, never cut mid-line."""
    n = len(f["pages"])
    lines = [f"Found on {n} page{'' if n == 1 else 's'}." if n else f["title"]]
    for example in f["examples"]:
        if len("\n".join([*lines, example])) > DESCRIPTION_MAX:
            break
        lines.append(example)
    return "\n".join(lines)


def is_code_fixable(finding_code: str) -> bool | None:
    """Whether a Site Audit finding is a code change the agent may offer; None if not ours."""
    if not finding_code.startswith(FINDING_PREFIX):
        return None
    name = finding_code[len(FINDING_PREFIX) :]
    rule = rules.RULES.get(name)
    if rule:
        return rule.code_fixable
    return name.split(":", 1)[0] in CODE_ENGINES


def _render(f: dict, crawl: dict) -> dict:
    """One Recommendation's fields, in the same shape the analyzer pipeline persists."""
    rule = f["rule"]
    effort = EFFORT[f["priority"]]
    kept = f["pages"][:MAX_PAGES_KEPT]
    kind = f["code"].removeprefix(FINDING_PREFIX) if rule else ""
    return {
        "finding_code": f["code"],
        "pillar": f["pillar"],
        "category": f["pillar"],
        "priority": f["priority"],
        "title": f["title"][:TITLE_MAX],
        "description": _description(f)[:DESCRIPTION_MAX],
        "action": (rule.guide() if rule else (f["fix"] or GENERIC_FIX))[:ACTION_MAX],
        "why": rule.why if rule else RATIONALE[f["pillar"]],
        "difficulty": rule.difficulty if rule else effort["difficulty"],
        "estimated_minutes": rule.minutes if rule else effort["minutes"],
        "xp_reward": rules.XP_BY_PRIORITY[f["priority"]],
        "source": "analyzer",
        "affected_pages": kept,
        "evidence": {"pages": len(f["pages"]), **page_values.evidence(kind, kept, crawl)},
    }


# ── Findings per engine ────────────────────────────────────────────────────


def _codoseo_issue_examples(check_id: str, page: dict) -> str:
    """The measured detail behind a check, e.g. how many H1s a page really has."""
    h1 = page.get("h1") or []
    if check_id == "h1_multiple":
        return f"{page['url']}: {len(h1)} H1 headings"
    if check_id == "h1_missing":
        return f"{page['url']}: no H1 in the page HTML"
    return ""


def _codoseo_checks(part: dict) -> list[dict]:
    checks = part.get("checks") or {}
    pages_by_check: dict[str, list[dict]] = {}
    for page in part.get("pages") or []:
        for check_id in page.get("issues") or []:
            if check_id not in CODOSEO_REPLACED:
                pages_by_check.setdefault(check_id, []).append(page)
    out = []
    for check_id, pages in pages_by_check.items():
        c = checks.get(check_id) or {}
        out.append(
            _finding(
                engine="codoseo",
                key=check_id,
                kind=check_id,
                severity=c.get("severity", "notice"),
                pillar=CODOSEO_PILLAR.get(c.get("category", ""), "technical"),
                title=c.get("title") or check_id,
                examples=[_codoseo_issue_examples(check_id, p) for p in pages],
                pages=[p["url"] for p in pages],
            )
        )
    return out


def _codoseo_speed(part: dict) -> list[dict]:
    """Server response time from CodoSEO's measurement, the one the Website tab shows."""
    slow = sorted(
        (
            p
            for p in part.get("pages") or []
            if p.get("status") == HTTP_OK and (p.get("response_ms") or 0) > rules.RESPONSE_GOOD_MS
        ),
        key=lambda p: -p["response_ms"],
    )
    if not slow:
        return []
    f = _finding(
        engine="codoseo",
        key="slow_response",
        kind="slow_response",
        examples=[
            f"{p['url']}: {p['response_ms']:,.0f} ms (target under {rules.RESPONSE_GOOD_MS} ms)" for p in slow
        ],
        pages=[p["url"] for p in slow],
    )
    f["priority"] = rules.response_priority(slow[0]["response_ms"])
    return [f]


def _codoseo(part: dict, job: dict) -> list[dict]:
    return _codoseo_checks(part) + _codoseo_speed(part)


def _siteone(part: dict, job: dict) -> list[dict]:
    out = []
    for f in part.get("findings") or []:
        severity = str(f.get("status", "")).lower()
        if severity not in ("critical", "warning", "notice"):
            continue  # OK / INFO are not problems
        text = f.get("text") or ""
        out.append(
            _finding(
                engine="siteone",
                key=f"{f.get('aplCode', '')}-{_slug(text)}",
                severity=severity,
                pillar="technical",
                title=text,
            )
        )
    return out


def _librecrawl_pillar(issue: str) -> str:
    low = issue.lower()
    if any(w in low for w in LIBRECRAWL_SCHEMA_WORDS):
        return "schema"
    return "content" if any(w in low for w in LIBRECRAWL_CONTENT_WORDS) else "technical"


def _librecrawl_kind(issue: str) -> str | None:
    """Broken images split by status: refused requests (403/406/429) are not broken images."""
    image = BROKEN_IMAGE.match(issue)
    if image:
        return "bot_blocked" if int(image.group(1)) in BOT_REFUSED else "broken_image"
    return LIBRECRAWL_KIND.get(issue)


def _librecrawl_pages(g: dict, kind: str | None) -> list[str]:
    """The group's pages minus the ones where the server refused us, not a real problem."""
    pages = g.get("pages") or []
    if kind == "bot_blocked":
        return pages
    if "refused_pages" in g:
        refused = set(g["refused_pages"])
        return [p for p in pages if p not in refused]
    # Snapshots from before refused_pages: all-or-nothing on the refused count.
    return [] if pages and g.get("refused", 0) >= len(pages) else pages


def _librecrawl(part: dict, job: dict) -> list[dict]:
    codoseo_ran = (job.get("codoseo") or {}).get("status") == "done"
    out = []
    for g in part.get("issues") or []:
        issue = g.get("issue") or ""
        if codoseo_ran and issue in LIBRECRAWL_REPLACED:
            continue
        kind = _librecrawl_kind(issue)
        pages = _librecrawl_pages(g, kind)
        if g.get("pages") and not pages:
            continue  # every page was refused by the server (rate limit / bot block)
        out.append(
            _finding(
                engine="librecrawl",
                key=_slug(issue),
                kind=kind,
                severity=g.get("type", "notice"),
                pillar=_librecrawl_pillar(issue),
                title=issue,
                examples=g.get("examples") or [],
                pages=pages,
            )
        )
    return out


def _lighthouse(part: dict, job: dict) -> list[dict]:
    return [
        _finding(
            engine="lighthouse",
            key=a["id"],
            severity="warning",
            pillar="technical",
            title=a.get("title", a["id"]),
            examples=a.get("examples") or [],
            fix=a.get("fix", ""),
            pages=a.get("pages") or [],
        )
        for a in part.get("failed") or []
    ]


def _geo(part: dict, job: dict) -> list[dict]:
    report = part.get("report") or {}
    out = []
    for category, items in (report.get("recommendations_by_category") or {}).items():
        for text in items or []:
            title = re.sub(r"\s+[-—–]\s+https?://\S+$", "", str(text)).strip()  # drop trailing doc link
            out.append(
                _finding(
                    engine="geo",
                    key=_slug(title),
                    severity="warning",
                    pillar=GEO_PILLAR.get(category, "content"),
                    title=title,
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


# Finding kinds a count-only tool (SiteOne says "3 page(s) without a meta description" and
# names none) can report, with the CodoSEO page field that is empty on the pages it means.
EMPTY_FIELD_KINDS = {
    "title_missing": "title",
    "description_missing": "meta_description",
    "h1_missing": "h1",
}
# The same for lengths: the field, the shortest and longest the tool accepts, and the findings
# that already list these pages when another engine ran.
LENGTH_KINDS = {
    "title_length": ("title", 10, 60, ("title_too_long", "title_too_short")),
    "description_length": ("meta_description", 50, 160, ("description_too_long", "description_too_short")),
}


def _has_problem(kind: str, page: dict) -> bool:
    """Whether CodoSEO's crawl shows this page has the problem a count-only tool reported."""
    if kind in EMPTY_FIELD_KINDS:
        return not page.get(EMPTY_FIELD_KINDS[kind])
    field, shortest, longest, _ = LENGTH_KINDS[kind]
    length = len(" ".join(str(page.get(field) or "").split()))
    return length > 0 and not shortest <= length <= longest


def _drop_repeats(by_code: dict[str, dict]) -> None:
    """Remove "too long or too short" when "too long" and "too short" list all its pages."""
    for kind, (_, _, _, others) in LENGTH_KINDS.items():
        code = f"{FINDING_PREFIX}{kind}"
        listed = [by_code[o] for o in (f"{FINDING_PREFIX}{k}" for k in others) if o in by_code]
        if code not in by_code or not listed:
            continue
        if set(by_code[code]["pages"]) <= {url for f in listed for url in f["pages"]}:
            del by_code[code]


def _backfill_pages(by_code: dict[str, dict], job: dict) -> None:
    """Name the pages for a finding that arrived as a bare count.

    Only pages where CodoSEO's crawl shows the problem are added, so a finding is never
    given pages it does not apply to; when the crawl shows none, it stays as it was.
    """
    crawl = job.get("codoseo") or {}
    if crawl.get("status") != "done":
        return
    pages = [p for p in crawl.get("pages") or [] if p.get("status") == HTTP_OK]
    for f in by_code.values():
        kind = f["code"].removeprefix(FINDING_PREFIX) if f.get("rule") else ""
        if f["pages"] or kind not in {*EMPTY_FIELD_KINDS, *LENGTH_KINDS}:
            continue
        f["pages"] = _unique([p["url"] for p in pages if _has_problem(kind, p)])


def _has_nothing_to_act_on(f: dict, crawl_checked: bool) -> bool:
    """True for a finding that names no page, gives no example and has no fix of its own.

    Its action would say "open the affected pages listed below" with no list, so it could
    never be completed. The tool's own sentence, which a catalogue match keeps as a
    technical detail, is not an example of anything. A kind the catalogue knows keeps its
    curated steps, except those a count-only tool reports (``EMPTY_FIELD_KINDS``,
    ``LENGTH_KINDS``): once CodoSEO's crawl has finished, loaded pages and shows none with
    the problem, the tool's count is not borne out.
    """
    examples = [e for e in f["examples"] if not e.startswith(TECHNICAL_DETAIL)]
    if f["pages"] or examples:
        return False
    if f["rule"] is None:
        return not f["fix"]
    kind = f["code"].removeprefix(FINDING_PREFIX)
    return crawl_checked and kind in {*EMPTY_FIELD_KINDS, *LENGTH_KINDS}


def recommendations(job: dict) -> list[dict]:
    """Every finding from every engine that finished, one Recommendation per kind of issue.

    The same kind reported by two engines (missing alt text from CodoSEO and LibreCrawl)
    becomes one Recommendation with the pages of both.
    """
    by_code: dict[str, dict] = {}
    for engine, findings in ENGINE_FINDINGS.items():
        part = job.get(engine) or {}
        if part.get("status") != "done":
            continue
        for f in findings(part, job):
            if tool_kinds.is_noise(engine, f["source_title"]):
                continue  # only reports a fact; nothing to fix
            if f["code"] in by_code:
                _merge(by_code[f["code"]], f)
            else:
                by_code[f["code"]] = f
    _backfill_pages(by_code, job)
    _drop_repeats(by_code)
    crawl = job.get("codoseo") or {}
    crawl_checked = crawl.get("status") == "done" and any(
        p.get("status") == HTTP_OK for p in crawl.get("pages") or []
    )
    return [_render(f, crawl) for f in by_code.values() if not _has_nothing_to_act_on(f, crawl_checked)]


# ── Competitors, score, Overview ───────────────────────────────────────────


def competitors(job: dict) -> list[dict]:
    """The brands AI names most (the Overview leaderboard, minus the brand itself, by name or site).

    The URL is the brand's domain as the Site Audit reported it; for runs made before it
    reported domains, the cited site whose name matches the brand; else empty.
    """
    ov = job.get("overview") or {}
    sites = [s["domain"] for s in (ov.get("citations") or {}).get("sources") or []]
    out = []
    for p in without_brand(ov.get("leaderboard") or []):
        if p.get("is_you"):
            continue
        key = brand_key(p["name"])
        site = p.get("domain") or next((d for d in sites if brand_key(d.split(".")[0]) == key), "")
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


def _intent(raw: str) -> str:
    low = (raw or "").lower()
    return "transactional" if any(w in low for w in TRANSACTIONAL_INTENT_WORDS) else "informational"


def prompt_answers(job: dict) -> list[dict]:
    """Every Prompt Rank prompt with each AI engine's answer, ready for PromptTrack / PromptResult
    rows. Google search results (`p["google"]`) are not AI answers and are not stored."""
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


# CodoSEO checks that are not actions of their own (a redirect or canonical is a state,
# not a problem; slow pages are judged on the measured time by _codoseo_speed).
CODOSEO_NOT_ACTIONS = {"redirected", "canonicalised"}


def check_label(check_id: str, title: str | None = None) -> str:
    """A CodoSEO check as people read it: the catalogue's label, CodoSEO's title, else
    the id in words ("links_to_redirect" -> "Links to redirect"). Never the raw id."""
    rule = rules.RULES.get(check_id)
    if rule:
        return rule.label
    if title:
        return title
    words = check_id.replace("_", " ").replace("-", " ").strip()
    return words[:1].upper() + words[1:]


def check_finding_code(check_id: str) -> str | None:
    """The finding code of the action raised for a CodoSEO check, so the Website tab can
    open it; None for checks that never become an action."""
    if check_id in CODOSEO_NOT_ACTIONS:
        return None
    return f"{FINDING_PREFIX}{check_id}" if check_id in rules.RULES else _code("codoseo", check_id)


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


def _penalty_reasons(report: dict) -> list[str]:
    """GEO Optimizer's negative signals, in plain words."""
    neg = report.get("negative_signals") or {}
    out = []
    if neg.get("has_broken_links"):
        n = neg.get("broken_links_count") or 0
        out.append(f"{n} broken link{'s' if n != 1 else ''}" if n else "Broken links")
    if neg.get("has_empty_links"):
        n = neg.get("empty_links_count") or 0
        out.append(f"{n} empty link{'s' if n != 1 else ''}" if n else "Empty links")
    checks = (
        ("is_thin_content", "Thin content"),
        ("cta_density_high", "Too many calls to action"),
        ("has_popup_signals", "Pop-ups"),
        ("has_keyword_stuffing", "Keyword stuffing"),
        ("has_mixed_signals", "Mixed signals"),
    )
    out += [label for key, label in checks if neg.get(key)]
    if neg and not neg.get("has_author_signal", True):
        out.append("No author shown")
    return out


def _geo_penalty(report: dict, shown: list[dict]) -> dict:
    """Points GEO Optimizer took off (0 or less), so the shown parts add up to the score.

    The score includes a negative-signals penalty and parts below zero; the parts are shown
    from 0, so the gap between their sum and the score is the penalty.
    """
    score = report.get("score")
    if not isinstance(score, (int, float)):
        return {"points": 0, "reasons": []}
    points = min(0, round(score - sum(p["points"] for p in shown)))
    return {"points": points, "reasons": _penalty_reasons(report) if points else []}


def _geo_llms(report: dict) -> dict:
    d = ((report.get("checks") or {}).get("llms_txt") or {}).get("details") or {}
    return {
        k: d.get(k)
        for k in ("found", "sections_count", "links_count", "word_count", "has_full", "validation_warnings")
    }


def _plain_geo_fixes(texts: list) -> list[str]:
    """GEO Optimizer's fixes in the catalogue's plain words: noise dropped, one line per kind."""
    out: list[str] = []
    for text in map(str, texts):
        if tool_kinds.is_noise("geo", text):
            continue
        kind = tool_kinds.kind_for("geo", "", text)
        line = rules.RULES[kind].label if kind else text
        if line not in out:
            out.append(line)
    return out[:GEO_MAX_RECOMMENDATIONS]


def geo_detail(job: dict) -> dict | None:
    """GEO Optimizer's AI readiness for Website > Crawlers: score, parts, AI crawlers, llms.txt, fixes."""
    part = job.get("geo") or {}
    report = part.get("report") or {}
    if part.get("status") != "done" or not report:
        return None
    breakdown, maxes = report.get("score_breakdown") or {}, report.get("score_max") or {}
    robots = ((report.get("checks") or {}).get("robots_txt") or {}).get("details") or {}
    parts = [
        {"key": k, "points": max(0, breakdown.get(k) or 0), "max": maxes[k]}
        for k in GEO_PARTS
        if maxes.get(k)
    ]
    return {
        "score": report.get("score"),
        "band": report.get("band"),
        "url": report.get("url"),
        "parts": parts,
        "penalty": _geo_penalty(report, parts),
        "bots": _geo_bots(report),
        "robots": {k: list(robots.get(k) or []) for k in ROBOTS_BOT_LISTS}
        | {"found": bool(robots.get("found"))},
        "llms_txt": _geo_llms(report),
        "recommendations": _plain_geo_fixes(report.get("recommendations") or []),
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
