"""The brand against its competitors, counted from the Overview's own answers.

Same rules as services/prompt_kpis.py: the latest non-empty answer per prompt and AI engine
in the period, the brand named by its stored flag and a competitor by its name in the text.
So a visibility or share of voice here is the leaderboard's number, never a second version.
A brand's place in an answer is the order the tracked brands are first named in."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from django.core.cache import cache

from ..models import AnalysisRun, Competitor, PromptCitation, PromptResult
from ..pipeline.ai_visibility import _build_brand_aliases, _match_brand, _split_pattern
from .cited_urls import display_url, page_key
from .domain_categories import normalize
from .own_brand import is_own_brand
from .prompt_kpis import Window, _pct, _round

MAX_PAGES = 100
CACHE_SECONDS = 600
YOU = 0  # the brand is always first in the list of brands

# The first pattern that fits a page's path says what kind of page it is.
PAGE_KINDS = (
    ("comparison", re.compile(r"\b(vs|versus|compare|comparison|alternatives?)\b", re.I)),
    ("tool", re.compile(r"\b(calculators?|tools?|generators?|checkers?|templates?)\b", re.I)),
    (
        "guide",
        re.compile(
            r"\b(blogs?|guides?|learn|articles?|news|resources|help|faqs?|how|what|support|docs)\b", re.I
        ),
    ),
    (
        "product",
        re.compile(
            r"\b(products?|collections?|shop|store|pricing|services?|features?|solutions?|p|plans)\b", re.I
        ),
    ),
)


@dataclass(frozen=True)
class Player:
    name: str
    domain: str
    aliases: list[str]
    competitor_id: int | None = None  # None = the brand itself


@dataclass
class Answer:
    id: int
    prompt: int
    engine: str
    at: datetime
    text: str
    order: list[int]  # the brands it names, first named first
    links: list[tuple[str, str, bool]] = field(default_factory=list)  # (url, host, on the brand's site)

    def rank(self, player: int) -> int | None:
        return self.order.index(player) + 1 if player in self.order else None


def players(run: AnalysisRun) -> list[Player]:
    """The brand, then each tracked competitor that isn't the brand itself."""
    name = run.brand_name or run.url or ""
    rivals = [
        Player(c.name or "", normalize(c.url or ""), _build_brand_aliases(c.name or "", c.url or ""), c.pk)
        for c in run.competitors.order_by("id")
        if not is_own_brand(c.name or "", c.url or "", run.brand_name or "", run.url or "")
    ]
    return [Player(name, normalize(run.url or ""), _build_brand_aliases(name, run.url or "")), *rivals]


def _position(aliases: list[str], text: str) -> int:
    """Where ``text`` (lowercase) first names the brand; its end when only a loose spelling matched."""
    found = [
        hit.start()
        for alias in aliases
        for hit in (
            re.search(rf"(?<![a-z]){re.escape(alias)}(?![a-z])", text),
            _split_pattern(alias).search(text),
        )
        if hit
    ]
    return min(found, default=len(text))


def naming_order(text: str, brand_named: bool, everyone: list[Player]) -> list[int]:
    lowered = text.lower()
    named = [
        i
        for i, player in enumerate(everyone)
        if (brand_named if i == YOU else _match_brand(player.aliases, text)[0])
    ]
    return sorted(named, key=lambda i: _position(everyone[i].aliases, lowered))


def _on_site(host: str, domain: str) -> bool:
    return bool(domain) and (host == domain or host.endswith(f".{domain}"))


def _all_answers(
    run: AnalysisRun, window: Window, engine: str | None, everyone: list[Player]
) -> list[Answer]:
    """Every answer in the window, oldest first, with who it names and what it links to."""
    rows = PromptResult.objects.filter(
        prompt_track__analysis_run=run,
        prompt_track__deleted_at__isnull=True,
        checked_at__gte=window.start,
        checked_at__lt=window.end,
    ).exclude(response_text="")
    if engine:
        rows = rows.filter(engine=engine)
    found = [
        Answer(
            id=r["id"],
            prompt=r["prompt_track_id"],
            engine=r["engine"],
            at=r["checked_at"],
            text=r["response_text"],
            order=naming_order(r["response_text"], r["brand_mentioned"], everyone),
        )
        for r in rows.order_by("checked_at", "id").values(
            "id", "prompt_track_id", "engine", "checked_at", "response_text", "brand_mentioned"
        )
    ]
    by_id = {a.id: a for a in found}
    links = PromptCitation.objects.filter(prompt_result_id__in=list(by_id)).exclude(domain="")
    for answer, url, domain, own in links.values_list("prompt_result_id", "url", "domain", "is_brand"):
        by_id[answer].links.append((url, normalize(domain), own))
    return found


def _latest(answers: list[Answer]) -> list[Answer]:
    """One answer per prompt and engine: the latest (``answers`` are oldest first)."""
    return list({(a.prompt, a.engine): a for a in answers}.values())


def _links_to(answer: Answer, player: int, domain: str) -> list[str]:
    return [url for url, host, own in answer.links if (own if player == YOU else _on_site(host, domain))]


def share_of_links(answer_ids: list[int], links: int) -> float | None:
    """``links`` as a share of every source these answers cite (the Overview's citation share)."""
    cited = PromptCitation.objects.filter(prompt_result_id__in=answer_ids).exclude(domain="")
    return _pct(links, cited.count())


def stats(answers: list[Answer], player: int, everyone: list[Player]) -> dict:
    """One brand's numbers over a set of answers."""
    ranks = [rank for a in answers if (rank := a.rank(player))]
    everybody = sum(len(a.order) for a in answers)
    return {
        "naming": len(ranks),
        "visibility": _pct(len(ranks), len(answers)),
        "share_of_voice": _pct(len(ranks), everybody),
        "first": sum(rank == 1 for rank in ranks),
        "position": _round(sum(ranks) / len(ranks)) if ranks else None,
        "citations": sum(len(_links_to(a, player, everyone[player].domain)) for a in answers),
    }


def _trend(answers: list[Answer], rival: int, everyone: list[Player]) -> list[dict]:
    """Both brands' numbers as they stood after each day with answers. The last point is
    today's numbers, and running one prompt again moves the line by that prompt only."""
    days: dict[str, list[Answer]] = defaultdict(list)
    for answer in answers:
        days[answer.at.date().isoformat()].append(answer)
    standing: dict[tuple[int, str], Answer] = {}
    points = []
    for day, found in days.items():
        standing.update({(a.prompt, a.engine): a for a in found})
        now = list(standing.values())
        points.append({"date": day, "you": stats(now, YOU, everyone), "rival": stats(now, rival, everyone)})
    return points


def page_kind(url: str) -> str:
    path = url.split("://", 1)[-1].partition("/")[2].split("?", 1)[0]
    if not path.strip("/"):
        return "home"
    words = re.sub(r"[-_/.]+", " ", path)
    return next((kind for kind, pattern in PAGE_KINDS if pattern.search(words)), "other")


def _cited_pages(answers: list[Answer], rival: int, everyone: list[Player]) -> list[dict]:
    """The competitor's pages AI linked to, and the brand's own page used for the same prompts."""
    pages: dict[str, dict] = {}
    own: dict[int, Counter] = defaultdict(Counter)
    for answer in answers:
        own[answer.prompt].update(display_url(u) for u in _links_to(answer, YOU, everyone[YOU].domain))
        for url in _links_to(answer, rival, everyone[rival].domain):
            blank = {"url": display_url(url), "citations": 0, "answers": {}, "engines": set(), "prompts": {}}
            page = pages.setdefault(page_key(url), blank)
            page["citations"] += 1
            page["answers"][answer.id] = True
            page["engines"].add(answer.engine)
            page["prompts"][answer.prompt] = True
    rows = []
    for page in sorted(pages.values(), key=lambda p: (-len(p["answers"]), -p["citations"], p["url"])):
        yours = sum((own[prompt] for prompt in page["prompts"]), Counter()).most_common(1)
        rows.append(
            {
                "url": page["url"],
                "kind": page_kind(page["url"]),
                "citations": page["citations"],
                "answers": list(page["answers"]),
                "engines": sorted(page["engines"]),
                "prompts": list(page["prompts"]),
                "your_page": yours[0][0] if yours else None,
            }
        )
    return rows


def _based_on(run: AnalysisRun, answers: list[Answer]) -> dict:
    return {
        "answers": len(answers),
        "prompts": len({a.prompt for a in answers}),
        "engines": len({a.engine for a in answers}),
        "last_checked": max((a.at for a in answers), default=None),
    }


def _prompts(run: AnalysisRun, answers: list[Answer]) -> list[dict]:
    asked = {a.prompt for a in answers}
    rows = run.prompt_tracks.filter(pk__in=asked).order_by("id").values_list("id", "prompt_text")
    return [{"id": pk, "text": text} for pk, text in rows]


def _naming_per_prompt(answers: list[Answer]) -> dict[int, Counter]:
    counts: dict[int, Counter] = defaultdict(Counter)
    for answer in answers:
        counts[answer.prompt].update(answer.order)
    return counts


def summary(run: AnalysisRun, window: Window) -> dict:
    """The Competitors page: every brand's visibility, and the prompts where one is ahead
    (named in more of the prompt's answers than the brand is)."""
    everyone = players(run)
    answers = _latest(_all_answers(run, window, None, everyone))
    naming = _naming_per_prompt(answers)
    ahead = {
        i: [prompt for prompt, count in naming.items() if count[i] > count[YOU]]
        for i in range(1, len(everyone))
    }
    leaders = [
        {**prompt, "competitor_id": everyone[best].competitor_id}
        for prompt in _prompts(run, answers)
        if (best := max(ahead, key=lambda i: naming[prompt["id"]][i], default=None)) is not None
        and prompt["id"] in ahead[best]
    ]
    rows = []
    for i, player in enumerate(everyone):
        named = sum(i in a.order for a in answers)
        rows.append(
            {
                "id": player.competitor_id,
                "name": player.name,
                "domain": player.domain,
                "naming": named,
                "visibility": _pct(named, len(answers)),
                "ahead_on": len(ahead.get(i, [])),
            }
        )
    rivals = sorted(rows[1:], key=lambda r: (-r["naming"], r["name"].lower()))
    return {"based_on": _based_on(run, answers), "you": rows[0], "competitors": rivals, "behind_on": leaders}


def _compare(
    run: AnalysisRun, rival: int, everyone: list[Player], window: Window, engine: str | None
) -> dict:
    history = _all_answers(run, window, engine, everyone)
    answers = _latest(history)
    links = [len([1 for a in answers for _ in _links_to(a, i, p.domain)]) for i, p in enumerate(everyone)]
    pages = _cited_pages(answers, rival, everyone)
    return {
        "based_on": _based_on(run, answers),
        "you": {
            "name": everyone[YOU].name,
            "domain": everyone[YOU].domain,
            **stats(answers, YOU, everyone),
        },
        "rival": {
            "id": everyone[rival].competitor_id,
            "name": everyone[rival].name,
            "domain": everyone[rival].domain,
            **stats(answers, rival, everyone),
        },
        "brands": [
            {
                "id": player.competitor_id,
                "name": player.name,
                "visibility": _pct(sum(i in a.order for a in answers), len(answers)),
                "share_of_voice": stats(answers, i, everyone)["share_of_voice"],
                # Of the links to any tracked brand's site, the share that go to this one.
                "citation_share": _pct(links[i], sum(links)),
            }
            for i, player in enumerate(everyone)
        ],
        "trend": _trend(history, rival, everyone),
        "prompts": _prompts(run, answers),
        "answers": [
            {
                "id": a.id,
                "prompt": a.prompt,
                "engine": a.engine,
                "checked_at": a.at,
                "text": a.text,
                "you": a.rank(YOU),
                "rival": a.rank(rival),
            }
            for a in answers
        ],
        "pages": pages[:MAX_PAGES],
        "total_pages": len(pages),
    }


def compare(
    run: AnalysisRun, competitor: Competitor, days: int, window: Window, engine: str | None
) -> dict | None:
    """The brand against one competitor; None when the competitor is the brand itself."""
    everyone = players(run)
    rival = next((i for i, p in enumerate(everyone) if p.competitor_id == competitor.pk), None)
    if rival is None:
        return None
    newest = (
        PromptResult.objects.filter(prompt_track__analysis_run=run)
        .order_by("-id")
        .values_list("id", flat=True)
    )
    tracks = run.prompt_tracks.filter(deleted_at__isnull=True).count()
    # Changes with any new answer, prompt or competitor, so a cached reply is never out of date.
    brands = "|".join(f"{p.competitor_id}:{p.name}:{p.domain}" for p in everyone)
    key = f"rival:v1:{run.pk}:{rival}:{days}:{engine}:{newest.first()}:{tracks}:{hash(brands)}"
    found = cache.get(key)
    if found is None:
        found = _compare(run, rival, everyone, window, engine)
        cache.set(key, found, CACHE_SECONDS)
    return found
