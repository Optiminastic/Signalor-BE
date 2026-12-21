"""The Overview numbers, computed the way signalor.ai computes them. Pure: no I/O, no web.

Formulas copied from signalor.ai so this module can move into apps/analyzer later:
- AI visibility, share of voice, citation share, sentiment:
  ranking-be apps/analyzer/services/prompt_kpis.py (kpis_for, _citation_share)
- Leaderboard, visibility by engine: signalor-new features/catalyst/overview-metrics.ts
- Citation changes: signalor-new features/catalyst/overview-citation-changes.ts
- Site errors: signalor-new features/catalyst/components/overview/ErrorsCard.tsx

Inputs are the tools' own results as stored by engines.py:
- prompts: Prompt Rank's job (brand, domain, engines, prompts[].answers / .google)
- the crawler parts of the job (codoseo, siteone, librecrawl, lighthouse)
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from urllib.parse import urlparse

GOOGLE = "Google"  # signalor.ai counts Google's top 10 as one more engine
TOP_COMPETITORS = 5  # players shown next to the brand (signalor: TREND_COMPETITORS + leaderboard)
STABLE_WITHIN = 0.5  # citation share moved less than this many points = stable
TOP_SOURCES = 8
TOP_ERRORS = 6
# CodoSEO / SiteOne / LibreCrawl severities -> signalor.ai's three levels.
SEVERITY = {
    "critical": "critical",
    "error": "critical",
    "warning": "warning",
    "notice": "notice",
    "info": "notice",
}
SEVERITY_ORDER = ("critical", "warning", "notice")


def _round(x: float) -> float:
    return round(x, 1)


def _pct(part: int, whole: int) -> float | None:
    return _round(100 * part / whole) if whole else None


def _host(url: str) -> str:
    host = (urlparse(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def brand_key(name: str) -> str:
    """One key per brand however AI spells it: "Otterly.AI", "OtterlyAI", "otterly.ai" -> "otterly"."""
    key = re.sub(r"[^a-z0-9]", "", name.lower())
    return key[:-2] if key.endswith("ai") and len(key) > 4 else key


# ── Answers ────────────────────────────────────────────────────────────────


def answers(prompts: dict) -> list[dict]:
    """Every answer as one flat row: one per prompt and engine, plus Google per prompt.

    Google's answer names the brand when any of the prompt's searches has the site in
    the top 10; its position is the best of them.
    """
    rows = []
    for i, p in enumerate(prompts.get("prompts") or []):
        for engine, a in (p.get("answers") or {}).items():
            rows.append(
                {
                    "prompt": i,
                    "engine": engine,
                    "position": a.get("position"),
                    "brands": a.get("brands") or [],
                    "domains": a.get("domains") or {},
                    "sources": a.get("sources") or [],
                    "cited": bool(a.get("cited")),
                }
            )
        searches = p.get("google") or []
        if searches:
            hits = [g["position"] for g in searches if g.get("position")]
            rows.append(
                {
                    "prompt": i,
                    "engine": GOOGLE,
                    "position": min(hits) if hits else None,
                    "brands": [],
                    "domains": {},
                    "sources": [],
                    "cited": bool(hits),
                }
            )
    return rows


def engines(prompts: dict) -> list[str]:
    names = list(prompts.get("engines") or [])
    if any(p.get("google") for p in prompts.get("prompts") or []):
        names.append(GOOGLE)
    return names


def _own_keys(prompts: dict) -> set[str]:
    """The brand's keys: its name and its site's name ("The 3D Printing Store India" and
    the3dprintingstore.in), since AI may call it by either."""
    domain = prompts.get("domain") or ""
    return {k for k in (brand_key(prompts.get("brand") or ""), brand_key(domain.split(".")[0])) if k}


def is_own_site(site: str, domain: str) -> bool:
    """The brand's site or one of its subdomains."""
    return bool(site and domain) and (site == domain or site.endswith(f".{domain}"))


def competitors(prompts: dict, rows: list[dict]) -> list[dict]:
    """The brands AI names most, other than the brand itself (by name or by site), with
    the spelling and domain used most."""
    own = _own_keys(prompts)
    domain = prompts.get("domain") or ""
    counts: Counter[str] = Counter()
    spellings: dict[str, Counter[str]] = defaultdict(Counter)
    domains: dict[str, Counter[str]] = defaultdict(Counter)
    for r in rows:
        for key, spelled in {brand_key(b): b for b in r["brands"] if b}.items():
            if key and key not in own:
                counts[key] += 1
                spellings[key][spelled] += 1
        for name, host in (r.get("domains") or {}).items():
            domains[brand_key(name)][host] += 1
    cited = _citation_counts(rows)
    rivals = (
        {
            "key": k,
            "name": spellings[k].most_common(1)[0][0],
            "domain": domains[k].most_common(1)[0][0] if domains[k] else _cited_site(k, cited),
        }
        for k, _ in counts.most_common()
    )
    return [c for c in rivals if not is_own_site(c["domain"], domain)][:TOP_COMPETITORS]


def _cited_site(key: str, cited: Counter[str]) -> str:
    """A cited site named like the brand (netlify.com for Netlify), most cited first; "" if none."""
    return next((site for site, _ in cited.most_common() if brand_key(site.split(".")[0]) == key), "")


def _names(row: dict, key: str) -> bool:
    return any(brand_key(b) == key for b in row["brands"])


# ── KPIs (prompt_kpis.kpis_for) ────────────────────────────────────────────


def citation_share(rows: list[dict], domain: str) -> float | None:
    """Answers that cite the brand's site, over all citations (signalor.ai's _citation_share)."""
    total = sum(len(r["sources"]) for r in rows)
    citing = sum(1 for r in rows if any(_host(u).endswith(domain) for u in r["sources"]))
    return _pct(citing, total)


def kpis(prompts: dict, rows: list[dict], rivals: list[dict]) -> dict:
    naming = [r for r in rows if r["position"]]
    rival = sum(1 for r in rows for c in rivals if _names(r, c["key"]))
    return {
        "ai_visibility": _pct(len(naming), len(rows)),
        "share_of_voice": _pct(len(naming), len(naming) + rival) if (naming or rival) else None,
        "citation_share": citation_share(rows, prompts.get("domain") or ""),
        "sentiment": None,  # Prompt Rank does not rate sentiment (signalor: shown only when AI names you)
        "answers": len(rows),
        "naming_answers": len(naming),
    }


# ── Leaderboard and engines (overview-metrics.ts) ──────────────────────────


def _visibility(rows: list[dict], is_brand: bool, key: str) -> float:
    hits = sum(1 for r in rows if (r["position"] if is_brand else _names(r, key)))
    return _pct(hits, len(rows)) or 0.0


def leaderboard(prompts: dict, rows: list[dict], rivals: list[dict], previous: dict | None) -> list[dict]:
    """Brand and competitors ranked by visibility, with the value in the previous run (None = new)."""
    llm_rows = [r for r in rows if r["engine"] != GOOGLE]  # only AI answers name competitors
    players = [
        {
            "name": prompts.get("brand") or prompts.get("domain"),
            "domain": prompts.get("domain") or "",
            "is_you": True,
            "visibility": _visibility(llm_rows, True, ""),
        }
    ]
    players += [
        {
            "name": c["name"],
            "domain": c.get("domain", ""),
            "is_you": False,
            "visibility": _visibility(llm_rows, False, c["key"]),
        }
        for c in rivals
    ]
    before = {}
    if previous:
        prev_rows = [r for r in answers(previous) if r["engine"] != GOOGLE]
        own = brand_key(previous.get("brand") or "")
        before[own] = _visibility(prev_rows, True, "")
        for c in competitors(previous, prev_rows):
            before[c["key"]] = _visibility(prev_rows, False, c["key"])
    for p in players:
        old = before.get(brand_key(p["name"] or ""))
        p["previous"] = old
        p["change"] = None if old is None else _round(p["visibility"] - old)
    return sorted(players, key=lambda p: -p["visibility"])


def by_engine(prompts: dict, rows: list[dict], rivals: list[dict]) -> list[dict]:
    """The brand's visibility per engine and its rank among the players on that engine."""
    out = []
    for engine in engines(prompts):
        er = [r for r in rows if r["engine"] == engine]
        you = _visibility(er, True, "")
        others = [_visibility(er, False, c["key"]) for c in rivals] if engine != GOOGLE else []
        # Unranked when no answer there named you (it would read #1 when everyone scored 0).
        rank = 1 + sum(1 for v in others if v > you) if you else None
        out.append({"engine": engine, "visibility": you, "rank": rank, "of": 1 + len(others)})
    return out


# ── Prompt performance ─────────────────────────────────────────────────────


def prompt_performance(prompts: dict, rows: list[dict]) -> dict:
    names = engines(prompts)
    table = []
    for i, p in enumerate(prompts.get("prompts") or []):
        pr = [r for r in rows if r["prompt"] == i]
        hits = [r["position"] for r in pr if r["position"]]
        table.append(
            {
                "prompt": p.get("prompt"),
                "intent": p.get("intent"),
                "engines": {r["engine"]: bool(r["position"]) for r in pr},
                "visibility": _pct(len(hits), len(pr)) or 0.0,
                "position": _round(sum(hits) / len(hits)) if hits else None,
            }
        )
    named = [t for t in table if t["visibility"]]
    positions = [r["position"] for r in rows if r["position"]]
    return {
        "prompts": len(table),
        "named": len(named),
        "share": _pct(len(named), len(table)) or 0.0,
        "avg_position": _round(sum(positions) / len(positions)) if positions else None,
        "naming_answers": len(positions),
        "answers": len(rows),
        "per_engine": [
            {"engine": e, "named": sum(1 for t in table if t["engines"].get(e)), "of": len(table)}
            for e in names
        ],
        "top": sorted(table, key=lambda t: (-t["visibility"], t["position"] or 99))[:5],
        "rows": table,  # every prompt, for cards that count over all of them
    }


# ── Citation changes (overview-citation-changes.ts) ────────────────────────


def _citation_counts(rows: list[dict]) -> Counter[str]:
    return Counter(_host(u) for r in rows for u in r["sources"] if _host(u))


def citation_changes(prompts: dict, rows: list[dict], rivals: list[dict], previous: dict | None) -> dict:
    now = _citation_counts(rows)
    total = sum(now.values())
    then = _citation_counts(answers(previous)) if previous else Counter()
    then_total = sum(then.values())
    domain = prompts.get("domain") or ""
    rival_keys = {c["key"] for c in rivals}
    out = []
    for site, count in now.most_common():
        share = _round(100 * count / total)
        old = _round(100 * then[site] / then_total) if previous and then[site] else None
        change = None if old is None else _round(share - old)
        status = (
            "stable"
            if not previous
            else "new"
            if change is None
            else "stable"
            if abs(change) < STABLE_WITHIN
            else "increased"
            if change > 0
            else "decreased"
        )
        out.append(
            {
                "domain": site,
                "count": count,
                "share": share,
                "change": change,
                "status": status,
                "is_you": site.endswith(domain) if domain else False,
                "is_competitor": brand_key(site.split(".")[0]) in rival_keys,
            }
        )
    return {"sources": out[:TOP_SOURCES], "total_sources": len(out), "has_previous": bool(previous)}


# ── Site errors (ErrorsCard.tsx) ───────────────────────────────────────────


def site_errors(job: dict) -> dict:
    """Findings from every crawler, in signalor.ai's three levels, worst first."""
    items: list[dict] = []
    codo = job.get("codoseo") or {}
    if codo.get("pages"):
        checks = codo.get("checks") or {}
        hits = Counter(i for p in codo["pages"] for i in p["issues"])
        for check_id, pages in hits.items():
            c = checks.get(check_id) or {}
            items.append(
                {
                    "severity": SEVERITY.get(c.get("severity"), "notice"),
                    "source": "CodoSEO",
                    "text": c.get("title") or check_id,
                    "pages": pages,
                }
            )
    for f in (job.get("siteone") or {}).get("findings") or []:
        level = SEVERITY.get(str(f.get("status")).lower())
        if level:
            items.append({"severity": level, "source": "SiteOne", "text": f.get("text"), "pages": None})
    for g in (job.get("librecrawl") or {}).get("issues") or []:
        items.append(
            {
                "severity": SEVERITY.get(g.get("type"), "notice"),
                "source": "LibreCrawl",
                "text": g.get("issue"),
                "pages": len(g.get("pages") or []),
            }
        )
    for a in (job.get("lighthouse") or {}).get("failed") or []:
        items.append(
            {
                "severity": "warning",
                "source": "Lighthouse",
                "text": a.get("title"),
                "pages": len(a.get("pages") or []),
            }
        )
    items.sort(key=lambda i: (SEVERITY_ORDER.index(i["severity"]), -(i["pages"] or 0)))
    pages = codo.get("pages") or []
    return {
        "pages_crawled": len(pages),
        "counts": {s: sum(1 for i in items if i["severity"] == s) for s in SEVERITY_ORDER},
        "top": items[:TOP_ERRORS],
        "all": items,
        "broken_links": sum(1 for p in pages if (p.get("status") or 0) >= 400),
        "redirects": sum(1 for p in pages if 300 <= (p.get("status") or 0) < 400),
        "security": sum(
            1
            for f in (job.get("siteone") or {}).get("findings") or []
            if "security" in str(f.get("aplCode", "")).lower() and f.get("status") in ("CRITICAL", "WARNING")
        ),
    }


# ── signalor.ai score (ranking-be apps/analyzer/pipeline/aggregator.py) ────

# aggregator.DEFAULT_WEIGHTS (weights v3). signalor.ai also has per-industry weights.
PILLAR_WEIGHTS = {
    "content": 0.25,
    "schema": 0.10,
    "eeat": 0.25,
    "technical": 0.15,
    "entity": 0.15,
    "ai_visibility": 0.10,
}
PILLAR_LABELS = {
    "content": "Content",
    "schema": "Schema",
    "eeat": "E-E-A-T",
    "technical": "Technical",
    "entity": "Entity",
    "ai_visibility": "AI visibility",
}
# CodoSEO checks that make a page weak as content (missing basics, thin or duplicate).
CONTENT_CHECKS = {
    "title_missing",
    "title_duplicate",
    "description_missing",
    "description_duplicate",
    "h1_missing",
    "thin_content",
    "content_duplicate",
}
SITEONE_SCALE = 10  # SiteOne scores 0-10
BLOCKED_SHARE = 0.5  # more than half the crawled pages refused = the site blocks crawlers


def _part_pct(parts: dict, maxes: dict, keys: tuple[str, ...]) -> float | None:
    top = sum(maxes.get(k, 0) for k in keys)
    return 100 * sum(max(0, parts.get(k, 0)) for k in keys) / top if top else None


def _mean(values: list[float | None]) -> float | None:
    vals = [v for v in values if v is not None]
    return sum(vals) / len(vals) if vals else None


def pillars(job: dict, prompts: dict | None) -> dict[str, float | None]:
    """Each pillar 0-100 from the tools' results; None when no tool measured it."""
    geo = (job.get("geo") or {}).get("report") or {}
    parts, maxes = geo.get("score_breakdown") or {}, geo.get("score_max") or {}
    codo = job.get("codoseo") or {}
    pages = [p for p in codo.get("pages") or [] if p.get("status") == 200]
    content_ok = (
        (100 * sum(1 for p in pages if not CONTENT_CHECKS & set(p["issues"])) / len(pages)) if pages else None
    )
    layers = [
        v for v in (geo.get("trust_stack") or {}).values() if isinstance(v, dict) and v.get("max_score")
    ]
    trust = 100 * sum(v["score"] for v in layers) / sum(v["max_score"] for v in layers) if layers else None
    lh = (job.get("lighthouse") or {}).get("summary") or {}
    lighthouse = _mean([lh.get(k) for k in ("performance", "best-practices", "seo")])
    siteone = (job.get("siteone") or {}).get("overall")
    rows = answers(prompts) if prompts else []
    llm = [r for r in rows if r["engine"] != GOOGLE]
    google = [r for r in rows if r["engine"] == GOOGLE]
    return {
        "content": _mean([_part_pct(parts, maxes, ("content", "meta")), content_ok]),
        "schema": _part_pct(parts, maxes, ("schema",)),
        "eeat": trust,
        "technical": _mean(
            [
                siteone * SITEONE_SCALE if siteone is not None else None,
                lighthouse * 100 if lighthouse is not None else None,
                (codo.get("report") or {}).get("health_score"),
                _part_pct(parts, maxes, ("robots", "llms", "signals", "ai_discovery")),
            ]
        ),
        "entity": _mean(
            [_part_pct(parts, maxes, ("brand_entity",)), _visibility(google, True, "") if google else None]
        ),
        "ai_visibility": _visibility(llm, True, "") if llm else None,
    }


def signalor_score(job: dict, prompts: dict | None) -> dict:
    """signalor.ai's composite: weighted pillars plus aggregator.compute_composite's caps.

    A pillar no tool measured is left out and the weights of the rest are scaled up,
    so a skipped engine does not count as 0. The caps apply only to measured pillars.
    """
    p = pillars(job, prompts)
    measured = {k: v for k, v in p.items() if v is not None}
    weight = sum(PILLAR_WEIGHTS[k] for k in measured)
    if not weight:
        return {"score": None, "pillars": [], "caps": [], "missing": list(p)}
    score = sum(v * PILLAR_WEIGHTS[k] for k, v in measured.items()) / weight
    caps = []
    ai, ent, con, eeat, tech = (p["ai_visibility"], p["entity"], p["content"], p["eeat"], p["technical"])
    if ai is not None and ent is not None and ai < 20 and ent < 20 and score > 50:
        score, caps = (
            50.0,
            caps + ["AI barely sees the brand (AI visibility and entity under 20): capped at 50"],
        )
    if con is not None and eeat is not None and con < 15 and eeat < 15 and score > 35:
        score, caps = 35.0, caps + ["Weak content and trust (both under 15): capped at 35"]
    if tech is not None and tech < 30 and score > 40:
        score, caps = 40.0, caps + ["Technical under 30: capped at 40"]
    if tech is not None and con is not None and tech > 50 and con < 10 and score < 15:
        score = 15.0  # aggregator's technical floor
    return {
        "score": round(score),
        "pillars": [
            {
                "key": k,
                "label": PILLAR_LABELS[k],
                "score": None if v is None else round(v),
                "weight": PILLAR_WEIGHTS[k],
            }
            for k, v in p.items()
        ],
        "caps": caps,
        "missing": [PILLAR_LABELS[k] for k, v in p.items() if v is None],
    }


def crawler_blocked(job: dict) -> bool:
    """True when most crawled pages were refused (403/406/429/999): results reflect the block."""
    pages = (job.get("codoseo") or {}).get("pages") or []
    refused = sum(1 for p in pages if p.get("status") in (403, 406, 429, 999))
    return bool(pages) and refused / len(pages) > BLOCKED_SHARE


# ── Everything for the page ────────────────────────────────────────────────


def build(job: dict, prompts: dict | None, previous: dict | None) -> dict:
    """The whole Overview. `prompts` is None until Prompt Rank finishes."""
    out: dict = {
        "errors": site_errors(job),
        "signalor": signalor_score(job, prompts),
        "blocked": crawler_blocked(job),
    }
    if prompts:
        rows = answers(prompts)
        rivals = competitors(prompts, rows)
        before = None
        if previous:
            prev_rows = answers(previous)
            before = kpis(previous, prev_rows, competitors(previous, prev_rows))
        out.update(
            brand=prompts.get("brand"),
            domain=prompts.get("domain"),
            kpis=kpis(prompts, rows, rivals),
            kpis_previous=before,
            leaderboard=leaderboard(prompts, rows, rivals, previous),
            engines=by_engine(prompts, rows, rivals),
            prompt_performance=prompt_performance(prompts, rows),
            citations=citation_changes(prompts, rows, rivals, previous),
        )
    return out
