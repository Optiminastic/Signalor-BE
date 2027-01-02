"""Citation gaps: the domains answer engines cite instead of you.

For a brand with no authority, on-page work has a ceiling. The engine retrieves
whatever already ranks, so getting *into those pages* beats publishing more of
your own. This ranks the domains that win your prompts and turns them into an
outreach list.

It is the strongest signal the product has, because it is **observed**: these are
the exact sources engines returned when they answered your tracked prompts and
did not mention you. Nothing here is inferred from a model's opinion of your
industry.

Two design points:

* **Ranked by distinct prompts won, not citation count.** A domain quoted five
  times inside one answer is one prompt, not five. Counting raw citations would
  promote whichever source happens to be verbose.
* **"Live" is verified, never self-reported.** A user can mark a target
  *pitched* or *dismissed*, but they cannot mark it done: that status is derived
  from ``brand_present_on_domain``, the same Serper check used elsewhere. An
  outreach tracker that trusts its own checkboxes drifts out of date within
  weeks.
"""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, dataclass, field

logger = logging.getLogger("apps")

# Ranked list length. Outreach is manual work; a list of eighty targets is a list
# nobody starts.
MAX_TARGETS = 15

# Open platforms and reference sites shown beside them: cited too, but not for sale.
MAX_OPEN_SITES = 25

# Presence checks are IO-bound and independent. Capped rather than one-per-target
# so a full list does not open MAX_TARGETS sockets at once.
_VERIFY_WORKERS = 6

# A domain must win at least this many prompts to be worth pitching. One is
# usually a coincidence of a single answer.
MIN_PROMPTS = 1

IDENTIFIED = "identified"
PITCHED = "pitched"
DISMISSED = "dismissed"
LIVE = "live"

USER_SETTABLE = {IDENTIFIED, PITCHED, DISMISSED}


@dataclass
class CitationGap:
    domain: str
    prompts_won: int
    citations: int
    example_prompts: list[str] = field(default_factory=list)
    example_url: str = ""
    status: str = IDENTIFIED
    brand_present: bool | None = None
    note: str = ""
    # Tracked competitors AI named in the answers that cited this domain.
    competitors_named: list[str] = field(default_factory=list)
    # Our marketplace listing for this exact domain, when we sell one.
    offer: dict | None = None
    # What kind of site it is (one of the 13 domain categories); None while it is being labelled.
    category: str | None = None
    # The AI engines that cited it, and whether it is a tracked competitor's own site.
    engines: list[str] = field(default_factory=list)
    is_competitor: bool = False
    # The brand's request for a backlink here ("new", "working", "declined"), and whether it can ask.
    request: str | None = None
    can_request: bool = False
    # Whether we sell this site ("exact"), one on the same topic ("similar", below) or neither
    # ("none"). None on a competitor's own site, and while the site's topic is being labelled.
    match: str | None = None
    similar: dict | None = None

    def as_dict(self) -> dict:
        return asdict(self)


# Academic and scholarly publishers. Engines cite them heavily for definitional
# and research-flavoured prompts, and they are real citations - but you cannot
# pitch your way into ScienceDirect. Listing them as outreach targets makes a
# quarter of the queue unactionable and teaches users to distrust the rest.
#
# Matched by suffix so subdomains (link.springer.com, eureka.patsnap.com) resolve
# without enumerating every one.
_ACADEMIC_SUFFIXES = (
    "sciencedirect.com",
    "doi.org",
    "springer.com",
    "researchgate.net",
    "academia.edu",
    "jstor.org",
    "nature.com",
    "wiley.com",
    "tandfonline.com",
    "sagepub.com",
    "ieee.org",
    "acm.org",
    "arxiv.org",
    "ssrn.com",
    "pubmed.ncbi.nlm.nih.gov",
    "ncbi.nlm.nih.gov",
    "semanticscholar.org",
    "patsnap.com",
    "mdpi.com",
    "frontiersin.org",
    "plos.org",
    "biomedcentral.com",
    "elsevier.com",
    "emerald.com",
    ".edu",
    ".ac.uk",
)


def _platform_domains() -> frozenset[str]:
    """Open platforms that are not discrete outreach targets.

    Shared with the GEO task generator rather than re-listed: "get mentioned on
    medium.com" is not a task anyone can complete, and any established brand is
    already there. If a third consumer appears this should move to a shared
    constants module.
    """
    from apps.analyzer.services.geo_tasks import _PLATFORM_DOMAINS

    return _PLATFORM_DOMAINS


# Open platforms a brand can still be placed on by hand: a post, an answer or an article.
_POSTABLE_PLATFORMS = frozenset({"reddit.com", "quora.com", "linkedin.com", "medium.com", "substack.com"})


def is_reachable_target(domain: str) -> bool:
    """Whether a brand could realistically earn a placement on this domain.

    A citation is not automatically an opportunity. Open platforms and academic
    publishers are cited constantly and cannot be pitched, so listing them turns
    an outreach queue into a reading list.
    """
    clean = (domain or "").lower().removeprefix("www.")
    if not clean:
        return False
    if clean in _platform_domains() - _POSTABLE_PLATFORMS:
        return False
    return not any(
        clean == suffix.lstrip(".") or clean.endswith(suffix if suffix.startswith(".") else f".{suffix}")
        for suffix in _ACADEMIC_SUFFIXES
    )


def _rival_aliases(run) -> list[tuple[str, list[str]]]:
    """(display name, aliases) for each tracked competitor. Never raises."""
    try:
        from apps.analyzer.services.prompt_kpis import _competitors

        return [(name or url, aliases) for name, url, aliases in _competitors(run) if aliases]
    except Exception:
        logger.warning("citation_gaps: competitor aliases unavailable", exc_info=True)
        return []


def _rivals_named(rivals: list[tuple[str, list[str]]], text: str) -> set[str]:
    if not text or not rivals:
        return set()
    from apps.analyzer.pipeline.ai_visibility import _match_brand

    return {name for name, aliases in rivals if _match_brand(aliases, text)[0]}


def collect_gaps(run) -> list[CitationGap]:
    """Domains cited when the brand was not, ranked by how many prompts they win."""
    return _scan(run)[0]


def _scan(run) -> tuple[list[CitationGap], int, list[CitationGap]]:
    """``(ranked gaps, prompts actually lost, open sites)``.

    Open sites are cited in the same answers but cannot be pitched (Reddit, YouTube,
    Wikipedia, universities). They complete the picture of what AI reads, and never
    count as a gap or a lost prompt.

    Only prompts the brand lost outright count. A prompt where the brand was
    already mentioned is not a gap, however many other sources were cited
    alongside it.

    The lost-prompt total is returned separately because it must be counted over
    every observed track before ``example_prompts`` is truncated to three and the
    list is cut to ``MAX_TARGETS`` - those caps exist for display. Deriving the
    headline number from them undercounted it, and counted prompt *text*, so two
    tracks that happened to share wording collapsed into one.
    """
    from apps.analyzer.models import PromptTrack

    own_domain = ""
    try:
        from urllib.parse import urlparse

        own_domain = urlparse(run.url or "").netloc.lower().removeprefix("www.")
    except Exception:
        pass

    prompts_by_domain: dict[str, set[int]] = {}
    citations_by_domain: dict[str, int] = {}
    example_url: dict[str, str] = {}

    tracks = PromptTrack.objects.filter(analysis_run=run, deleted_at__isnull=True).prefetch_related(
        "results__citations"
    )
    rivals = _rival_aliases(run)
    named_by_domain: dict[str, set[str]] = {}
    engines_by_domain: dict[str, set[str]] = {}
    competitor_domains: set[str] = set()
    prompt_text: dict[int, str] = {}

    for track in tracks:
        results = list(track.results.all())
        if not results:
            continue  # never fired -> unknown, not a loss
        if any(r.brand_mentioned for r in results):
            continue  # brand appears somewhere -> not a gap
        prompt_text[track.id] = track.prompt_text or ""

        for result in results:
            named = _rivals_named(rivals, result.response_text or "")
            for citation in result.citations.all():
                domain = (citation.domain or "").lower().removeprefix("www.")
                if not domain or citation.is_brand:
                    continue
                if domain == own_domain:
                    continue
                prompts_by_domain.setdefault(domain, set()).add(track.id)
                named_by_domain.setdefault(domain, set()).update(named)
                citations_by_domain[domain] = citations_by_domain.get(domain, 0) + 1
                example_url.setdefault(domain, citation.url or "")
                engines_by_domain.setdefault(domain, set()).add(result.engine)
                if citation.is_competitor:
                    competitor_domains.add(domain)

    gaps = [
        CitationGap(
            domain=domain,
            prompts_won=len(track_ids),
            citations=citations_by_domain.get(domain, 0),
            example_prompts=[prompt_text.get(t, "") for t in sorted(track_ids)][:3],
            example_url=example_url.get(domain, ""),
            competitors_named=sorted(named_by_domain.get(domain, set()), key=str.lower),
            engines=sorted(engines_by_domain.get(domain, set())),
            is_competitor=domain in competitor_domains,
        )
        for domain, track_ids in prompts_by_domain.items()
        if len(track_ids) >= MIN_PROMPTS
    ]
    gaps.sort(key=lambda g: (-g.prompts_won, -g.citations, g.domain))
    targets = [g for g in gaps if is_reachable_target(g.domain)]
    open_sites = [g for g in gaps if not is_reachable_target(g.domain)]
    lost = len({t for d, ids in prompts_by_domain.items() if is_reachable_target(d) for t in ids})
    return targets[:MAX_TARGETS], lost, open_sites[:MAX_OPEN_SITES]


def _open_site_dict(gap: CitationGap) -> dict:
    return {
        "domain": gap.domain,
        "prompts_won": gap.prompts_won,
        "citations": gap.citations,
        "example_url": gap.example_url,
        "category": gap.category,
    }


def _stored_status(org, domains: list[str]) -> dict[str, tuple[str, str]]:
    """{domain: (status, note)} for whatever the user has already set."""
    from apps.analyzer.models import CitationOutreach

    if org is None or not domains:
        return {}
    rows = CitationOutreach.objects.filter(organization=org, domain__in=domains)
    return {r.domain: (r.status, r.note) for r in rows}


def _verify_live(brand: str, domain: str, industry: str = "") -> bool | None:
    """Whether the brand is now present on the domain. ``None`` = unknown."""
    from apps.analyzer.pipeline.offpage_presence import brand_present_on_domain

    try:
        return brand_present_on_domain(brand, domain, industry=industry)
    except Exception:
        logger.warning("citation_gaps: presence check failed for %s", domain, exc_info=True)
        return None


def _verify_all(brand: str, gaps: list) -> None:
    """Presence-check every gap concurrently, updating each in place. Never raises.

    One outbound search per domain and up to ``MAX_TARGETS`` of them, so doing
    this sequentially put ~15 round trips on a request thread. The checks are
    independent and IO-bound, which is exactly the shape the rest of the codebase
    fans out (see ``llm.ask_answer_engines``).
    """
    if not gaps:
        return
    with ThreadPoolExecutor(max_workers=min(_VERIFY_WORKERS, len(gaps))) as pool:
        results = list(pool.map(lambda g: _verify_live(brand, g.domain), gaps))
    for gap, present in zip(gaps, results, strict=True):
        gap.brand_present = present
        if present is True:
            gap.status = LIVE


def _attach_offers(gaps: list) -> None:
    """Mark gaps we can sell a placement on. Never raises: offers are a bonus."""
    try:
        from apps.analyzer.services.marketplace import offers_for

        offers = offers_for([g.domain for g in gaps])
    except Exception:
        logger.warning("citation_gaps: marketplace offers unavailable", exc_info=True)
        return
    for gap in gaps:
        gap.offer = offers.get(gap.domain)


def _attach_categories(run, gaps: list) -> int:
    """Label each gap's site with its category. Returns how many are still being labelled.
    A failure leaves them unlabelled: the list is still useful without the grouping."""
    from .domain_categories import categories_for

    try:
        categories, pending = categories_for(run, [g.domain for g in gaps])
    except Exception:
        logger.exception("citation_gaps: categories failed for run %s", getattr(run, "id", "?"))
        return 0
    for gap in gaps:
        gap.category = categories.get(gap.domain)
    return pending


def _attach_matches(run, gaps: list) -> None:
    """The inventory match on each gap. Never raises: without it the list is still useful."""
    from . import gap_match

    try:
        gap_match.attach(run, gaps)
    except Exception:
        logger.exception("citation_gaps: inventory match failed for run %s", getattr(run, "id", "?"))


def _attach_requests(org, gaps: list) -> dict:
    """Backlink requests on each gap, and what is left this month. Never raises."""
    from . import backlink_requests

    try:
        backlink_requests.attach(org, gaps)
        return backlink_requests.allowance(org)
    except Exception:
        logger.exception("citation_gaps: backlink requests unavailable")
        return {"limit": backlink_requests.MONTHLY_LIMIT, "used": 0}


def report_for_run(run, *, verify: bool = True) -> dict:
    """Ranked citation-gap outreach list for a run. Never raises.

    ``verify=False`` skips the per-domain presence checks, which cost one search
    each. Useful for a fast read where only the ranking matters.
    """
    try:
        gaps, lost, open_sites = _scan(run)
    except Exception:
        logger.exception("citation_gaps: collection failed for run %s", getattr(run, "id", "?"))
        return {"targets": [], "open_sites": [], "summary": {"total": 0, "prompts_lost": 0, "live": 0}}

    org = getattr(run, "organization", None)
    stored = _stored_status(org, [g.domain for g in gaps])
    brand = (getattr(run, "brand_name", "") or "").strip()

    pending = []
    for gap in gaps:
        status, note = stored.get(gap.domain, (IDENTIFIED, ""))
        gap.note = note
        gap.status = status
        # A user may mark pitched or dismissed; "live" is only ever earned by
        # actually appearing on the domain.
        if verify and brand and status != DISMISSED:
            pending.append(gap)

    _verify_all(brand, pending)
    _attach_offers(gaps)
    _attach_matches(run, gaps)
    pending_categories = _attach_categories(run, [*gaps, *open_sites])
    requests = _attach_requests(org, gaps)

    return {
        "targets": [g.as_dict() for g in gaps],
        "open_sites": [_open_site_dict(g) for g in open_sites],
        "requests": requests,
        "summary": {
            "total": len(gaps),
            "prompts_lost": lost,
            "live": sum(1 for g in gaps if g.status == LIVE),
            "pitched": sum(1 for g in gaps if g.status == PITCHED),
            "pending_categories": pending_categories,
        },
    }


def set_status(org, domain: str, status: str, note: str = "") -> dict:
    """Record the user's outreach state for one domain.

    ``live`` is rejected: it is derived from a presence check, not claimed. That
    keeps the pipeline honest as it ages.
    """
    from apps.analyzer.models import CitationOutreach

    # Types are checked, not assumed: these arrive straight from a JSON request
    # body, so a client sending {"domain": 123} would otherwise reach .strip() and
    # raise AttributeError - a 500 for what is plainly a bad request. ValueError is
    # what the view already translates into a typed 400.
    # ``status`` is checked alongside them because ``x in <set>`` *raises*
    # TypeError for an unhashable value: a body of {"status": ["pitched"]} never
    # reached the membership verdict, it crashed on the way there.
    if not isinstance(domain, str) or not isinstance(note, str) or not isinstance(status, str):
        raise ValueError("domain, status and note must be strings")

    clean = domain.strip().lower().removeprefix("www.")
    if not clean:
        raise ValueError("domain is required")
    if status not in USER_SETTABLE:
        raise ValueError(f"status must be one of {sorted(USER_SETTABLE)}; 'live' is verified, not set")

    row, _created = CitationOutreach.objects.update_or_create(
        organization=org,
        domain=clean,
        defaults={"status": status, "note": note[:500]},
    )
    return {"domain": row.domain, "status": row.status, "note": row.note}
