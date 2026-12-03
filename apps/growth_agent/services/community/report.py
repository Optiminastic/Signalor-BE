"""
The Social pages (Reddit, Quora): where the brand's category is discussed on each platform.

Two sources, both already collected elsewhere, so this module makes no network calls:

- **Cited by AI**: Reddit/Quora URLs that ChatGPT, Perplexity, Gemini... cited when
  answering the brand's tracked prompts (``PromptCitation`` from prompt tracking).
- **Discussed**: threads Google returns for each tracked prompt (``PromptPresence``,
  the weekly Serper search).

Without Agent mode (no ``GrowthProgram``) only the first source exists: the page still
works from the brand's analysis, and the weekly search starts once Agent mode is on.

Only titles, snippets and links are used: Reddit and Quora pages are never fetched,
and engagement numbers (upvotes, comments) aren't available without a Reddit data
agreement, so the report says so instead of estimating them. Every count is computed
here; no model is asked to guess.
"""

from __future__ import annotations

from apps.analyzer.models import Competitor, PromptCitation, PromptResult, PromptTrack
from apps.organizations.models import Organization

from ...models import AgentActionLog, GrowthProgram, PromptPresence
from ..execution.brand import display_name
from ..positioning.inputs import bare_domain
from ..prompt_presence import check as presence
from . import threads as t
from . import topic

MAX_THREADS = 60
MAX_QUESTIONS = 12
MAX_OPPORTUNITIES = 8
MAX_COMPETITORS = 5


def _prompt_run(organization):
    """The newest analysis that has tracked prompts (the same one prompt presence reads)."""
    track = (
        PromptTrack.objects.filter(analysis_run__organization=organization, deleted_at__isnull=True)
        .select_related("analysis_run")
        .order_by("-analysis_run__created_at", "id")
        .first()
    )
    return track.analysis_run if track else None


def _competitor_names(organization) -> list[str]:
    """Names from the newest analysis that found competitors."""
    newest = (
        Competitor.objects.filter(analysis_run__organization=organization)
        .order_by("-analysis_run__created_at")
        .values_list("analysis_run_id", flat=True)
        .first()
    )
    if newest is None:
        return []
    names = Competitor.objects.filter(analysis_run_id=newest).order_by("id").values_list("name", flat=True)
    return list(dict.fromkeys(n.strip() for n in names if n and n.strip()))[:MAX_COMPETITORS]


def _citations(run, platform: str) -> list[dict]:
    if run is None:
        return []
    rows = PromptCitation.objects.filter(
        prompt_result__prompt_track__analysis_run=run,
        prompt_result__prompt_track__deleted_at__isnull=True,
        domain__iendswith=t.HOSTS[platform],
    ).values(
        "url",
        "domain",
        "title",
        "snippet",
        "position",
        "prompt_result__engine",
        "prompt_result__prompt_track__prompt_text",
    )
    return [r for r in rows if t.on_platform(platform, r["domain"])]


def _presence_rows(program: GrowthProgram | None, platform: str) -> list[PromptPresence]:
    if program is None:
        return []
    week = (
        PromptPresence.objects.filter(program=program)
        .order_by("-week")
        .values_list("week", flat=True)
        .first()
    )
    if week is None:
        return []
    return list(PromptPresence.objects.filter(program=program, week=week, platform=platform))


def _engine_label(engine: str) -> str:
    try:
        return PromptResult.Engine(engine).label
    except ValueError:
        return engine


def collect(organization: Organization, platform: str, program: GrowthProgram | None) -> list[t.Thread]:
    """Every thread for the platform, merged by thread key, best first."""
    merged: dict[str, t.Thread] = {}

    def thread_for(url: str) -> t.Thread | None:
        found = t.ref(platform, url)
        if found is None:
            return None
        return merged.setdefault(found.key, t.Thread(ref=found))

    for c in _citations(_prompt_run(organization), platform):
        thread = thread_for(c["url"])
        if thread is not None:
            thread.absorb(title=c["title"], snippet=c["snippet"], position=0)
            thread.engines.add(_engine_label(c["prompt_result__engine"]))
            thread.cited_for.add(c["prompt_result__prompt_track__prompt_text"].strip())
    for row in _presence_rows(program, platform):
        thread = thread_for(row.url)
        if thread is not None:
            thread.absorb(title=row.title, snippet=row.snippet, position=row.position)
            thread.discussed_for.add(row.prompt)
    return sorted(merged.values(), key=t.Thread.rank)


def _mark_names(found: list[t.Thread], *, brand: str, domain: str, rivals: list[str]) -> None:
    for thread in found:
        text = f"{thread.title} {thread.snippet}"
        thread.mentions_brand = bool(t.names_in(text, [brand])) or (bool(domain) and domain in text.lower())
        thread.competitors = set(t.names_in(text, rivals))


def _thread_row(platform: str, thread: t.Thread) -> dict:
    return {
        "key": thread.ref.key,
        "url": thread.ref.url,
        "title": thread.title or thread.ref.url,
        "snippet": thread.snippet,
        "community": thread.ref.community,
        "engines": sorted(thread.engines),
        "cited_for": sorted(thread.cited_for),
        "discussed_for": sorted(thread.discussed_for),
        "mentions_brand": thread.mentions_brand,
        "competitors": sorted(thread.competitors),
        "is_question": t.is_question(platform, thread.title),
    }


def _communities(rows: list[dict]) -> list[dict]:
    counts: dict[str, list[int]] = {}
    for r in rows:
        if r["community"]:
            tally = counts.setdefault(r["community"], [0, 0])
            tally[0] += 1
            tally[1] += bool(r["engines"])
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1][1], -kv[1][0], kv[0]))
    return [{"name": name, "threads": n, "cited": cited} for name, (n, cited) in ordered]


def _share_of_voice(rows: list[dict], *, brand: str, rivals: list[str]) -> list[dict]:
    voices = [{"name": brand, "threads": sum(r["mentions_brand"] for r in rows), "is_brand": True}]
    voices += [
        {"name": rival, "threads": sum(rival in r["competitors"] for r in rows), "is_brand": False}
        for rival in rivals
    ]
    return sorted(voices, key=lambda v: (-v["threads"], not v["is_brand"]))


def _summary(rows: list[dict]) -> dict:
    return {
        "cited_threads": sum(bool(r["engines"]) for r in rows),
        "discussed_threads": sum(bool(r["discussed_for"]) for r in rows),
        "brand_threads": sum(r["mentions_brand"] for r in rows),
        "competitor_threads": sum(bool(r["competitors"]) for r in rows),
        "communities": len({r["community"] for r in rows if r["community"]}),
    }


def _checked_at(program: GrowthProgram | None) -> str | None:
    if program is None:
        return None
    last = (
        AgentActionLog.objects.filter(program=program, action=presence.CHECKED)
        .order_by("-created_at")
        .first()
    )
    return last.created_at.isoformat() if last else None


def thread_rows(
    organization: Organization, platform: str, program: GrowthProgram | None
) -> tuple[list[dict], int]:
    """(on-topic thread rows best first, how many off-topic threads were left out). No network."""
    org = organization
    brand, domain, rivals = display_name(org), bare_domain(org.url or ""), _competitor_names(org)
    found = collect(org, platform, program)
    _mark_names(found, brand=brand, domain=domain, rivals=rivals)
    rows = [_thread_row(platform, thread) for thread in found]
    words = topic.words_for(org)
    kept = [r for r in rows if topic.matches(words, f"{r['title']} {r['snippet']}")]
    return kept, len(rows) - len(kept)


def opportunities(rows: list[dict]) -> list[dict]:
    """Questions where the brand isn't mentioned yet, best first: the threads worth an honest reply."""
    return [r for r in rows if r["is_question"] and not r["mentions_brand"]]


def report(organization: Organization, platform: str, program: GrowthProgram | None = None) -> dict:
    """What a Social page shows; ``program`` is None when Agent mode is off. No network."""
    org = organization
    brand, rivals = display_name(org), _competitor_names(org)
    rows, off_topic = thread_rows(org, platform, program)
    questions = [r for r in rows if r["is_question"]]
    return {
        "platform": platform,
        "brand": brand,
        "agent_mode": program is not None,
        "checked_at": _checked_at(program),
        "checking": program is not None and presence.checking(program),
        "tracked_prompts": len(presence.tracked_prompts_for(org)),
        "engagement_available": False,
        "topic_words": topic.words_for(org),
        "reply_facts": topic.facts_for(org),
        "off_topic_hidden": off_topic,
        "summary": _summary(rows),
        "threads": rows[:MAX_THREADS],
        "communities": _communities(rows),
        "share_of_voice": _share_of_voice(rows, brand=brand, rivals=rivals),
        "questions": questions[:MAX_QUESTIONS],
        "opportunities": opportunities(rows)[:MAX_OPPORTUNITIES],
    }
