"""The ten measurements: facts in, checks out. Pure: no network, no database.

What is checked, and its weight, follows published studies of what AI engines name and cite:
brand mentions track AI visibility more than links do, matching the buyer's question matters
most on the page, stated prices, specs and evidence help, and formatting and llms.txt don't."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from datetime import date

from ..page_preview import BLOCKED_MESSAGE
from . import markup
from .engine import Check, Measure, yes
from .offsite import Offsite
from .pages import THIN_WORDS, PageFacts

GOOD_PROFILES = 3
GOOD_REFERRING_DOMAINS = 1000  # full marks; scored on a log scale, like mentions
GOOD_MENTIONING_SITES = 500
GOOD_EDITORIAL = 20
GOOD_PLATFORM_RESULTS = 5
GOOD_CITATION_SHARE = 20  # % of AI citations going to the brand's own site for full marks
ENGINES = 4
FRESH_DAYS = ((90, 1.0), (180, 0.75), (365, 0.5))
YEAR = 365
# Weights by how closely mentions there track AI visibility, and how often AI cites the site.
PLATFORM_WEIGHTS = {"YouTube": 35, "Reddit": 20, "Review sites": 15, "LinkedIn": 15, "Quora": 15}
OFFERS = (markup.PRODUCT,)
UNCHECKED = "Couldn't be checked"


@dataclass(frozen=True)
class Signals:
    """Everything known about the site. None = not measured."""

    brand: str
    pages: list[PageFacts]
    bots: list[dict] = field(default_factory=list)
    sitemap: bool | None = None
    authority: dict | None = None  # {"rating": 0-100, "referring_domains": n}
    offsite: Offsite = field(default_factory=Offsite)
    prompt_match: float | None = None  # 0-1, how well the pages answer the tracked prompts
    prompt_pages: float | None = None  # 0-1, share of prompts with their own page
    prompts: int = 0
    visibility: float | None = None
    citation_share: float | None = None
    engines_naming: int | None = None
    today: date = field(default_factory=date.today)

    @property
    def read(self) -> list[PageFacts]:
        return [p for p in self.pages if p.ok]

    @property
    def unread(self) -> str:
        """Why no page could be read, for a sentence about either site."""
        refused = any(p.error == BLOCKED_MESSAGE for p in self.pages)
        return "The website blocked our visit" if refused else "The website didn't open for us"


def _needs(s: Signals, what: str) -> Measure:
    return Measure(reason=f"{s.unread}, so we couldn't read {what}.")


def _squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _named(brand: str, text: str) -> bool:
    return bool(_squash(brand)) and _squash(brand) in _squash(text)


def _average(values: list[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def _log_share(count: int, full: int) -> float:
    return math.log10(1 + count) / math.log10(1 + full)


def _links_to(pages: list[PageFacts], *words: str) -> bool:
    return any(word in link for p in pages for link in p.trust_links for word in words)


def _found(names: list[str]) -> str:
    return ", ".join(names) or "None found"


def _of(part: list, whole: list, noun: str = "pages") -> str:
    return f"{len(part)} of {len(whole)} {noun}"


def _count(number: int, noun: str) -> str:
    return f"{number:,} {noun}{'' if number == 1 else 's'}"


def _known(label: str, weight: int, value: bool | None, detail: str = "") -> Check:
    """A yes/no check that may not have been possible."""
    return Check(label, weight, None, UNCHECKED) if value is None else yes(label, weight, value, detail)


def _share(label: str, weight: int, pages: tuple[list[PageFacts], list[PageFacts]]) -> Check:
    """How many of the pages pass; left out when there is no page to judge."""
    passing, judged = pages
    if not judged:
        return Check(label, weight, None, "No such pages read")
    return Check(label, weight, len(passing) / len(judged), _of(passing, judged))


def brand_entity(s: Signals) -> Measure:
    if not s.read:
        return _needs(s, "its homepage and About page")
    home, off = s.read[0], s.offsite
    names = [n for p in s.read for n in p.schema_names]
    profiles = sorted({name for p in s.read for name in p.profiles})
    known = None if off.wikidata is None else (off.wikidata + bool(off.wikipedia)) / 2
    where = [n for n, found in (("Wikidata", off.wikidata), ("Wikipedia", off.wikipedia)) if found]
    return Measure(
        [
            Check(
                "Websites that mention your brand",
                30,
                None if off.sites is None else _log_share(off.sites, GOOD_MENTIONING_SITES),
                UNCHECKED if off.sites is None else _count(off.sites, "site"),
            ),
            _known("Google shows a knowledge panel for you", 15, off.panel),
            Check("Wikidata and Wikipedia", 10, known, UNCHECKED if known is None else _found(where)),
            yes("Organization markup names your brand", 15, any(_named(s.brand, n) for n in names)),
            yes(
                "Brand name in the homepage title or heading", 10, _named(s.brand, f"{home.title} {home.h1}")
            ),
            Check("Links to your official profiles", 15, len(profiles) / GOOD_PROFILES, _found(profiles)),
            yes("About page", 5, _links_to(s.read, "about")),
        ]
    )


def content_authority(s: Signals) -> Measure:
    if not s.read:
        return _needs(s, "the text of its pages")
    offers = [p for p in s.read if p.kind in OFFERS]
    reading = [p for p in s.read if p.kind != markup.CONTACT]  # a contact page is meant to be short
    return Measure(
        [
            _share("Product pages state the price", 20, ([p for p in offers if p.price], offers)),
            _share("Product pages give specifications", 15, ([p for p in offers if p.specs], offers)),
            Check(
                "Numbers, sources and quotes behind claims",
                20,
                _average([(p.eeat.get("evidence_score") or 0) / 100 for p in s.read]),
            ),
            Check("Clear, deep pages", 25, _average([p.content_score for p in s.read]) / 100),
            _share(
                "Main pages with enough text", 10, ([p for p in reading if p.words >= THIN_WORDS], reading)
            ),
            yes("Compares options for buyers", 10, any(p.compares for p in s.read)),
        ]
    )


def third_party(s: Signals) -> Measure:
    checks: list[Check] = []
    if s.authority is not None:
        rating, domains = s.authority["rating"], s.authority["referring_domains"]
        checks = [
            Check("Domain rating", 30, rating / 100, f"{rating} of 100"),
            Check(
                "Sites linking to you",
                35,
                _log_share(domains, GOOD_REFERRING_DOMAINS),
                _count(domains, "site"),
            ),
        ]
    if s.offsite.editorial is not None:
        found = s.offsite.editorial
        checks.append(
            Check("News and blogs that mention you", 35, found / GOOD_EDITORIAL, _count(found, "site"))
        )
    return Measure(checks, "" if checks else "Backlink and mention data isn't available right now.")


def _without_javascript(s: Signals) -> Check:
    label = "Key details visible without JavaScript"
    compared = [p for p in s.read if p.hidden is not None]
    if not compared:
        return Check(label, 20, None, UNCHECKED)
    clear = [p for p in compared if not p.hidden]
    kinds = sorted({term for p in compared for term in p.hidden or []})
    detail = _of(clear, compared) + (f"; hidden: {', '.join(kinds)}" if kinds else "")
    return Check(label, 20, len(clear) / len(compared), detail)


def _rules_only(s: Signals) -> str:
    """Why an unread site has no crawlability score. Its rules alone don't show who gets in."""
    known = [b for b in s.bots if b["allowed"] is not None]
    allowed = [b for b in known if b["allowed"]]
    rules = (
        f"Its robots.txt allows {_of(allowed, known, 'AI bots')}, but that alone doesn't show they get in."
        if known
        else "Its robots.txt, the file that says which bots may visit, couldn't be read either."
    )
    return f"{s.unread}, so we can't tell whether AI bots get in. {rules}"


def crawlability(s: Signals) -> Measure:
    if not s.read:
        return Measure(reason=_rules_only(s))
    checks: list[Check] = []
    if s.bots:
        ruled = [b for b in s.bots if b["allowed"] is not None]
        allowed = [b for b in ruled if b["allowed"]]
        seen = [b for b in s.bots if b["access"] in ("ok", "blocked", "challenge")]
        let_in = [b for b in seen if b["access"] == "ok"]
        checks += [
            Check(
                "robots.txt lets AI bots in",
                30,
                len(allowed) / len(ruled) if ruled else None,
                _of(allowed, ruled, "bots") if ruled else UNCHECKED,
            ),
            Check(
                "AI bots get the page when they visit",
                20,
                len(let_in) / len(seen) if seen else None,
                _of(let_in, seen, "bots") if seen else UNCHECKED,
            ),
        ]
    open_pages = [p for p in s.read if not p.noindex]
    checks += [
        _share("Main pages load and can be indexed", 20, (open_pages, s.pages)),
        _without_javascript(s),
        _known("Sitemap", 10, s.sitemap),
    ]
    return Measure(checks)


def semantic(s: Signals) -> Measure:
    if s.prompt_match is None:
        if not s.read:
            return _needs(s, "its pages to compare them with your prompts")
        if not s.prompts:
            return Measure(reason="Needs tracked prompts to compare your pages with.")
        return Measure(reason="We couldn't compare your pages with your prompts this time.")
    compared = f"{_count(s.prompts, 'prompt')} compared"
    own = s.prompt_pages
    return Measure(
        [
            Check("Your pages answer your tracked prompts", 70, s.prompt_match, compared),
            Check(
                "Prompts with their own page",
                30,
                own,
                UNCHECKED if own is None else f"{round(own * s.prompts)} of {s.prompts} prompts",
            ),
        ]
    )


def structured_data(s: Signals) -> Measure:
    if not s.read:
        return _needs(s, "the markup in its pages")
    types = sorted({t for p in s.read for t in p.schema_types})
    if not types:
        return Measure([yes("Structured data on your main pages", 100, False, "None found")])
    judged = [p for p in s.read if p.schema_fits is not None]
    complete = [p.schema_complete for p in s.read if p.schema_complete is not None]
    true = [p.schema_true for p in s.read if p.schema_true is not None]
    return Measure(
        [
            _share("The right markup for each page", 50, ([p for p in judged if p.schema_fits], judged)),
            Check("Markup is filled in", 30, _average(complete) if complete else None, _found(types[:6])),
            Check(
                "Markup matches what the page shows",
                20,
                _average(true) if true else None,
                "" if true else "Nothing to compare",
            ),
        ]
    )


def eeat(s: Signals) -> Measure:
    if not s.read:
        return _needs(s, "its contact, policy and author pages")

    def any_page(group: str, key: str) -> bool:
        return any((p.eeat.get(group) or {}).get(key) for p in s.read)

    policies = {
        "privacy": _links_to(s.read, "privacy"),
        "terms": _links_to(s.read, "terms", "/tos"),
        "refunds": _links_to(s.read, "refund", "return"),
    }
    have = [name for name, found in policies.items() if found]
    author = any_page("identity", "author_found")
    return Measure(
        [
            yes("Contact details", 20, _links_to(s.read, "contact", "mailto:", "tel:")),
            Check("Privacy, terms and refund pages", 20, len(have) / len(policies), _found(have)),
            Check(
                "Named authors with a bio",
                15,
                (0.5 if author else 0) + (0.5 if any_page("identity", "author_bio") else 0),
            ),
            yes("First-hand experience", 15, any_page("experience", "experience_phrases")),
            yes("Reviews or ratings on your site", 10, any(p.reviews for p in s.read)),
            _review_sites(s.offsite),
        ]
    )


def _review_sites(off: Offsite) -> Check:
    label = "Rating on review sites"
    if off.rating is not None:
        return Check(label, 20, off.rating / 5, f"{off.rating:g} of 5 on {off.rating_source}")
    if off.platforms.get("Review sites") is None:
        return Check(label, 20, None, UNCHECKED)
    return Check(label, 20, 0.0, "None found")


def freshness(s: Signals) -> Measure:
    if not s.read:
        return _needs(s, "the dates on its pages")
    dates = [p.updated for p in s.read if p.updated]
    if not dates:
        return Measure(reason="Your pages and sitemap give no published or updated dates.")
    newest = max(dates)
    age = (s.today - newest).days
    recent = [d for d in dates if (s.today - d).days <= YEAR]
    return Measure(
        [
            Check(
                "Recently updated",
                50,
                next((score for days, score in FRESH_DAYS if age <= days), 0.0),
                f"Newest date: {newest:%d %b %Y}",
            ),
            Check("Main pages updated in the past year", 50, len(recent) / len(s.read), _of(recent, s.read)),
        ]
    )


def multiplatform(s: Signals) -> Measure:
    checks = []
    for platform, weight in PLATFORM_WEIGHTS.items():
        found = s.offsite.platforms.get(platform)
        checks.append(
            Check(
                f"Others mention you on {platform}"
                if platform != "Review sites"
                else "Listed on review sites",
                weight,
                None if found is None else found / GOOD_PLATFORM_RESULTS,
                UNCHECKED if found is None else _count(found, "page") + " found",
            )
        )
    known = any(c.value is not None for c in checks)
    return Measure(checks, "" if known else "Mentions on other platforms couldn't be checked right now.")


def llm_mentions(s: Signals) -> Measure:
    if s.visibility is None:
        return Measure(reason="No AI answers yet.")
    share, naming = s.citation_share, s.engines_naming
    return Measure(
        [
            Check("AI visibility", 40, s.visibility / 100, f"{s.visibility:g}% of answers"),
            Check(
                "AI engines that name you",
                30,
                None if naming is None else naming / ENGINES,
                UNCHECKED if naming is None else f"{naming} of {ENGINES} engines",
            ),
            Check(
                "Your site among AI's sources",
                30,
                None if share is None else share / GOOD_CITATION_SHARE,
                "No citations yet" if share is None else f"{share:g}% of citations",
            ),
        ]
    )


MEASURES = {
    "brand_entity": brand_entity,
    "content_authority": content_authority,
    "third_party": third_party,
    "crawlability": crawlability,
    "semantic": semantic,
    "structured_data": structured_data,
    "eeat": eeat,
    "freshness": freshness,
    "multiplatform": multiplatform,
    "llm_mentions": llm_mentions,
}


def measure_all(signals: Signals) -> dict[str, Measure]:
    return {key: measure(signals) for key, measure in MEASURES.items()}
