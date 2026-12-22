"""Page Enhancer, section by section: gaps, rewrites with marked phrases, a score.

For one of the brand's own pages: read its content as sections (``page_sections``),
ask the brand-grounded writer what each section is missing (buyer phrases, local
places, internal links) and how to rewrite it within its guardrail, fact-check the
rewrites, and score the page by how many target phrases it already covers.

The rewrite marks what it added with ``[[p:...]]`` (primary phrase), ``[[l:...]]``
(local place) and ``[[k:anchor|/path]]`` (internal link). The markers are parsed
here into plain segments, so the client renders text, never HTML. Links are only
kept when they point at a page we know is on the brand's site.

The result is saved per page, so reopening a page costs no AI call. Nothing is
applied here: the person applies a section through the editor's existing route.
"""

from __future__ import annotations

import contextvars
import logging
import re
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from html import escape
from urllib.parse import urlparse

from django.utils import timezone
from pydantic import BaseModel, Field

from apps.growth_agent.services.execution.brand import brand_card, brand_facts, display_name
from apps.growth_agent.services.execution.safety import fact_check_text
from apps.growth_agent.services.execution.writer import KNOWLEDGE_CHARS, WRITER_TIER
from core.llm import usage
from core.llm.structured import ask_structured
from core.observability import tracing

from ..integration_resolve import resolve_store_integration_for_run
from ..models import AnalysisRun, ContentPageAudit
from ..site_audit.client import SiteAuditBlocked, SiteAuditClient, SiteAuditError, renderer_configured
from . import content_optimisation, page_enhancer, reference_pages
from .content_optimisation import list_pages_for_run
from .page_findings import page_findings, with_owner_facts
from .page_sections import Section, parse_sections
from .section_edit_rules import is_locked, is_quote_section, keep_edit, overused

logger = logging.getLogger(__name__)

PURPOSE = "content-page-sections"
MAX_TOKENS = 4000
MAX_TARGETS = 6
MAX_LINK_CHOICES = 40
MAX_EDITS_PER_SECTION = 2
MIN_LINKED_SECTIONS = 3
MARKER_RE = re.compile(r"\[\[(p|l|k):([^\]]+)\]\]")
HTML_TAG_RE = re.compile(r"</?[a-zA-Z][^>]*>")
KIND = {"p": "primary", "l": "local", "k": "link"}


class BlockEdit(BaseModel):
    block: int = Field(description="Index of the block to rewrite, from the section's BLOCKS")
    new_text: str = Field(description="The rewritten text with [[p:]], [[l:]] and [[k:anchor|/path]] markers")
    why: str = Field(
        default="",
        description="One plain sentence for the owner: which buyer question or problem this change answers",
    )


class SectionPlan(BaseModel):
    section: int = Field(description="The section's number from the SECTIONS list")
    gap: str = Field(description="One sentence: what this section is missing, quoting the missing phrases")
    primary: list[str] = Field(default_factory=list, description="Buyer phrases this section should contain")
    local: list[str] = Field(default_factory=list, description="Local places this section should name")
    edits: list[BlockEdit] = Field(default_factory=list)
    fixes: list[int] = Field(
        default_factory=list, description="Ids of the PROBLEMS this section's edits actually fix"
    )


class NeedsFacts(BaseModel):
    problem: int = Field(description="A PROBLEM's id that no edit can fix without new facts")
    missing: str = Field(description="The facts the owner must give, e.g. 'fabric weight and shrinkage'")


class SectionsPlan(BaseModel):
    sections: list[SectionPlan] = Field(default_factory=list)
    needs_facts: list[NeedsFacts] = Field(default_factory=list)


def _section_listing(sections: list[Section]) -> str:
    parts = []
    for s in sections:
        blocks = "\n".join(
            f"  [{b['index']}] ({b['tag']}{', locked' if is_locked(b) else ''}) {b['text']}" for b in s.blocks
        )
        lock = " (LOCKED: customers' own words, never edit)" if is_quote_section(s.heading) else ""
        parts.append(
            f"SECTION {s.index}: {s.heading}{lock}\nFORMAT: {s.format_label}\nGUARDRAIL: {s.guardrail}\n{blocks}"
        )
    return "\n\n".join(parts)


def build_prompt(context: dict, sections: list[Section]) -> str:
    asked = "\n".join(f"- {p}" for p in context["prompts"]) or "(none tracked yet)"
    links = "\n".join(f"- {path} ({title or 'untitled'})" for path, title in context["links"]) or "(none)"
    found = (
        "\n".join(
            f"- #{f['action_id']} {f['title']}: {f['description']}" for f in context.get("findings", [])
        )
        or "(none)"
    )
    return (
        f"Brand: {context['brand']}\nPage on the brand's own site: {context['url']}\n\n"
        "THE PAGE, AS SECTIONS (the brand speaking for itself; trust it over other notes):\n"
        f"{_section_listing(sections)}\n\n"
        f"WHAT BUYERS ASK AI ENGINES:\n{asked}\n\n"
        f"PROBLEMS THE SITE ANALYSIS FOUND ON THIS PAGE (fix them where a section's edits allow):\n{found}\n\n"
        f"MORE FACTS FROM THE BRAND'S SITE (use only where they agree with the page):\n"
        f"{context['knowledge'] or '(none)'}\n\n"
        f"PAGES ON THE BRAND'S SITE YOU MAY LINK TO:\n{links}\n\n"
        "YOUR BRIEF, FOR EVERY SECTION\n"
        f"1. primary: up to {MAX_TARGETS // 2} short topic phrases (2-6 words, e.g. 'personalized name planks') "
        "drawn from the buyer questions above that fit what this section is about. Never a whole question, "
        "never first person ('my', 'I'). local: up to 2 real places (city, area, country) the page or facts "
        "name for where the brand sells or delivers; leave empty if none are stated.\n"
        "2. gap: one plain sentence for the owner naming what buyers search for that this section misses, "
        "quoting the phrases.\n"
        f"3. edits: at most {MAX_EDITS_PER_SECTION} edits per section, on the lines that matter most (the "
        "section's main heading or its descriptive sentences). Never edit a line marked locked: prices, "
        "buttons, ratings and short labels stay exactly as they are. Obey the section's GUARDRAIL: keep its "
        "format, item count and roughly its length.\n"
        "4. Each edit must add at least one marked phrase, place or link. Work them into the sentence's own "
        "grammar so it reads as if the brand wrote it: no brackets, no keyword lists, no repeated words.\n"
        "5. Internal links: for every section whose topic matches a page in the list above (a collection, "
        "occasion, FAQ or about page), make one of its edits add a link to that page with a natural anchor "
        "taken from the sentence. Most sections on a home or category page have a matching page: add links "
        f"in at least {MIN_LINKED_SECTIONS} sections when the list has pages.\n"
        "6. new_text is plain text, no HTML. Mark each added primary phrase as [[p:phrase]], each place as "
        "[[l:place]], each link as [[k:anchor text|/path]] using only paths from the list.\n"
        "7. Never invent facts: no new prices, numbers, dates, awards or claims the page or facts don't "
        "state. If a section is already strong, return no edits for it.\n"
        "8. why: for each edit, one plain sentence (max 25 words) telling the owner why this line should "
        "change: quote the buyer question or PROBLEM it answers and what the current line misses. No "
        "promises about rankings or numbers.\n"
        f"9. Never use these generic phrases: {', '.join(page_enhancer.GENERIC_PHRASES)}. No hype, no emoji."
        "\n10. PROBLEMS: for each section whose edits fix one, list its #id in that section's fixes (only "
        "when the edits really fix it). A problem that needs facts the page and facts don't give (sizes, "
        "materials, specs, policies, numbers) goes in needs_facts with what's missing; never invent them."
    )


def _path(url: str) -> str:
    """URL path without a trailing slash, so /gifts and /gifts/ are the same page."""
    return urlparse(url).path.rstrip("/") or "/"


def parse_segments(text: str, allowed_paths: set[str]) -> list[dict]:
    """Split marked text into plain segments; drop links to unknown pages."""
    segments: list[dict] = []
    pos = 0
    for match in MARKER_RE.finditer(text):
        if match.start() > pos:
            segments.append({"kind": "text", "text": text[pos : match.start()]})
        kind, body = KIND[match.group(1)], match.group(2).strip()
        if kind == "link":
            anchor, _, href = body.partition("|")
            path = _path(href.strip())
            segment = {"kind": "link", "text": anchor.strip(), "path": path}
            segments.append(segment if path in allowed_paths else {"kind": "text", "text": anchor.strip()})
        else:
            segments.append({"kind": kind, "text": body})
        pos = match.end()
    if pos < len(text):
        segments.append({"kind": "text", "text": text[pos:]})
    return [s for s in segments if s["text"]]


def plain_text(segments: list[dict]) -> str:
    return " ".join("".join(s["text"] for s in segments).split())


def _targets(plan: SectionPlan) -> list[str]:
    seen, out = set(), []
    for phrase in [*plan.primary, *plan.local]:
        key = phrase.strip().lower()
        if key and key not in seen:
            seen.add(key)
            out.append(phrase.strip())
    return out[:MAX_TARGETS]


def _edits(section: Section, plan: SectionPlan, rules: dict) -> list[dict]:
    """The plan's rewrites that pass every rule in ``section_edit_rules``."""
    by_index = {b["index"]: b for b in section.blocks}
    out, used = [], set()
    if is_quote_section(section.heading):
        return []
    for edit in plan.edits:
        if len(out) >= MAX_EDITS_PER_SECTION:
            break
        block = by_index.get(edit.block)
        if block is None or edit.block in used:
            continue
        cleaned = HTML_TAG_RE.sub(" ", edit.new_text)
        segments = parse_segments(" ".join(cleaned.split()), rules["allowed_paths"])
        proposed = plain_text(segments)
        if not proposed or proposed == block["text"]:
            continue
        if not keep_edit(block, proposed, segments, rules["page_text"]):
            continue
        if overused(segments, rules["phrase_uses"]):
            continue
        used.add(edit.block)
        out.append(
            {
                "block": edit.block,
                "current": block["text"],
                "proposed": proposed,
                "segments": segments,
                "why": " ".join(edit.why.split())[:240],
            }
        )
    return out


def _section_result(section: Section, plan: SectionPlan | None, rules: dict) -> dict:
    targets = _targets(plan) if plan else []
    lowered = section.text.lower()
    present = sum(1 for t in targets if t.lower() in lowered)
    edits = _edits(section, plan, rules) if plan else []
    added = [s for e in edits for s in e["segments"] if s["kind"] != "text"]
    return {
        "index": section.index,
        "code": section.code,
        "heading": section.heading,
        "format": section.format,
        "format_label": section.format_label,
        "guardrail": section.guardrail,
        "gap": (plan.gap.strip()[:300] if plan and edits else ""),
        "blocks": section.blocks,
        "edits": edits,
        "targets_total": len(targets),
        "targets_present": present,
        "added": {kind: sum(1 for s in added if s["kind"] == kind) for kind in ("primary", "local", "link")},
        "fixes": sorted(
            {i for i in (plan.fixes if plan and edits else []) if i in rules.get("finding_ids", ())}
        ),
    }


def page_score(sections: list[dict]) -> int:
    """Share of target phrases the live page already contains, 0-100."""
    total = sum(s["targets_total"] for s in sections)
    if not total:
        return 100
    return round(100 * sum(s["targets_present"] for s in sections) / total)


def page_context(run: AnalysisRun, url: str, title: str) -> dict:
    org = run.organization
    own = _path(url)
    links: dict[str, str] = {}
    for page in list_pages_for_run(run):
        path = _path(page["url"])
        if path != own and path not in links:
            links[path] = " ".join((page.get("title") or "").split())[:80]
    links = dict(list(links.items())[:MAX_LINK_CHOICES])
    return {
        "brand": display_name(org),
        "url": url,
        "prompts": page_enhancer._prompts(run),
        "findings": page_findings(run, url),
        "knowledge": with_owner_facts(org, brand_facts(org, title or url, KNOWLEDGE_CHARS)),
        "links": sorted(links.items()),
        "link_paths": sorted(links),
    }


def check_results(results: list[dict], context: dict, sections: list[Section]) -> tuple[bool, list[str]]:
    proposed = [e["proposed"] for s in results for e in s["edits"]]
    if not proposed:
        return True, []
    blocks = [b for s in sections for b in s.blocks]
    sources = page_enhancer.fact_check_sources(blocks, context["knowledge"])
    verdict = fact_check_text("\n\n".join(proposed), context["brand"], sources)
    return verdict.passed, list(verdict.issues)


def page_html(run: AnalysisRun, url: str) -> bytes | str:
    """The page's HTML: through the brand's connected WordPress/Shopify plugin when
    there is one, else as a browser shows it (the Site Audit service's headless Chromium,
    the same reader as the preview). Without that service (local development): the public
    page, then the site audit crawler if a firewall turns our reader away."""
    integration = resolve_store_integration_for_run(run.organization, url) if run.organization_id else None
    if integration:
        body, title, _ = content_optimisation._fetch_via_plugin(integration, url)
        if body:
            return f"<html><head><title>{escape(title)}</title></head><body><main>{body}</main></body></html>"
    if renderer_configured():
        return _rendered(url)
    try:
        return page_enhancer._fetch_html(url)
    except page_enhancer.PageEnhancerError as blocked:
        if str(blocked) != page_enhancer.BLOCKED_MESSAGE:
            raise
        return _via_site_audit(url, blocked)


def _rendered(url: str) -> str:
    try:
        return SiteAuditClient.from_settings().render(url)
    except SiteAuditBlocked as exc:
        raise page_enhancer.PageEnhancerError(page_enhancer.BLOCKED_MESSAGE) from exc
    except SiteAuditError as exc:
        logger.info("site audit render failed for %s: %s", url, exc)
        raise page_enhancer.PageEnhancerError(str(exc) or "Couldn't load the page.") from exc


def _via_site_audit(url: str, blocked: page_enhancer.PageEnhancerError) -> str:
    """Our reader was turned away; read the page the way the site audit crawler does."""
    try:
        html = SiteAuditClient.from_settings().page_html(url)
    except SiteAuditError as exc:
        logger.info("site audit page read failed for %s: %s", url, exc)
        raise blocked from exc
    if not html:
        raise blocked
    return html


@contextmanager
def _scan_trace(run: AnalysisRun, url: str) -> Iterator[None]:
    """One Langfuse trace per scan, filed under the brand's account, and the scan's AI
    spend counted against that account like an analysis run. Never raises."""
    org = run.organization
    email = (run.email or "").strip().lower()
    usage.bind_run(run)
    tracing.start_run(
        f"page-enhancer-{run.pk}-{uuid.uuid4().hex[:8]}",
        url=url,
        organization=getattr(org, "name", "") or "",
        user_id=email,
        session_id=f"org-{org.id}" if org else email,
        tags=["page-enhancer"],
        extra={"page": url},
    )
    try:
        yield
    finally:
        tracing.end_run()
        usage.unbind()


def audit_page(run: AnalysisRun, url: str) -> dict:
    """Scan one of the brand's pages and save the result. Raises PageEnhancerError."""
    if not page_enhancer.is_brand_page(run, url):
        raise page_enhancer.PageEnhancerError("Pick a page on this brand's own site.")
    title, sections = parse_sections(page_html(run, url))
    if not sections:
        raise page_enhancer.PageEnhancerError("Couldn't find any readable content on this page.")
    context = page_context(run, url, title)
    with _scan_trace(run, url):
        return _write_and_save(run, url, (title, sections, context))


def plan_results(run: AnalysisRun, context: dict, sections: list[Section]) -> list[dict]:
    """Ask the writer for each section's rewrites and keep only those that pass every rule."""
    plan = ask_structured(
        build_prompt(context, sections),
        SectionsPlan,
        system=page_enhancer.enhancer_system(brand_card(run.organization)),
        tier=WRITER_TIER,
        max_tokens=MAX_TOKENS,
        temperature=0.4,
        purpose=PURPOSE,
    )
    if plan is None:
        raise page_enhancer.PageEnhancerError("The agent couldn't read this page right now. Try again.")
    plans = {p.section: p for p in plan.sections}
    finding_ids = {f["action_id"] for f in context.get("findings", [])}
    rules = {
        "allowed_paths": set(context["link_paths"]),
        "page_text": " ".join(s.text for s in sections),
        "phrase_uses": {},
        "finding_ids": finding_ids,
    }
    results = [_section_result(s, plans.get(s.index), rules) for s in sections]
    context["needs_facts"] = _needs_facts(plan, finding_ids, results)
    return results


def _needs_facts(plan: SectionsPlan, finding_ids: set[int], results: list[dict]) -> list[dict]:
    """Problems no kept edit fixes and the writer said need the owner's facts (one per problem)."""
    fixed = {i for r in results for i in r["fixes"]}
    out: dict[int, str] = {}
    for need in plan.needs_facts:
        if need.problem in finding_ids and need.problem not in fixed and need.missing.strip():
            out.setdefault(need.problem, " ".join(need.missing.split())[:200])
    return [{"action_id": k, "missing": v} for k, v in out.items()]


def _write_and_save(run: AnalysisRun, url: str, page: tuple) -> dict:
    title, sections, context = page
    # Ideas from the pages AI cites run beside the rewrite (same trace and usage context).
    with ThreadPoolExecutor(1) as pool:
        ideas = pool.submit(
            contextvars.copy_context().run, reference_pages.reference_ideas, run, context, sections
        )
        results = plan_results(run, context, sections)
        references = ideas.result()
    passed, issues = check_results(results, context, sections)
    result = {
        "url": url,
        "title": title,
        "score": page_score(results),
        "sections": results,
        "check_passed": passed,
        "check_issues": issues,
        "findings": context.get("findings", []),
        "needs_facts": context.get("needs_facts", []),
        # Additions suggested from the pages AI engines cite for this page's buyer questions.
        "references": references,
        # Scans saved before this flag never matched actions to sections: rescan to link them.
        "actions_linked": True,
        "scanned_at": timezone.now().isoformat(),
    }
    save_audit(run, url, result)
    return result


def _without_previous(result: dict, scanned_at: str) -> dict:
    """A saved scan as the "previous" of the next one: one level deep, dated."""
    old = {k: v for k, v in result.items() if k != "previous"}
    old.setdefault("scanned_at", scanned_at)
    return old


def save_audit(run: AnalysisRun, url: str, result: dict) -> None:
    """Save a page's scan. A rescan keeps the scan it replaces as ``previous``, so the
    owner can compare the two; older scans are dropped."""
    row = ContentPageAudit.objects.filter(organization=run.organization, url=url).first()
    if row and (row.result or {}).get("sections"):
        result["previous"] = _without_previous(row.result, row.updated_at.isoformat())
    ContentPageAudit.objects.update_or_create(
        organization=run.organization,
        url=url,
        defaults={"analysis_run": run, "result": result, "score": result["score"]},
    )


def saved_audit(run: AnalysisRun, url: str) -> dict | None:
    row = ContentPageAudit.objects.filter(organization=run.organization, url=url).first()
    if row is None:
        return None
    return {**row.result, "scanned_at": row.result.get("scanned_at") or row.updated_at.isoformat()}


def pages_with_scores(run: AnalysisRun) -> list[dict]:
    """The brand's pages, each with its saved score (None until scanned)."""
    scores = dict(ContentPageAudit.objects.filter(organization=run.organization).values_list("url", "score"))
    return [{**p, "score": scores.get(p["url"])} for p in list_pages_for_run(run)]
