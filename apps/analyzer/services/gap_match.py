"""The inventory match on each citation gap: can we place the brand on this site?

- ``exact``: we sell this very site, so it can be ordered.
- ``similar``: we don't, but we sell a site on the same topic. It is offered as a different
  site and never as the cited one.
- ``none``: we sell neither.

A cited site's topics come from one batched model call, saved per domain in DomainTopic and
shared by every brand. Until they are known the gap has no tier yet: it is never guessed.
"""

from __future__ import annotations

import json
import logging
import re
import threading
from collections import Counter

from django.core.cache import cache
from django.db import close_old_connections

from . import marketplace
from .marketplace_facets import LOW_SPAM_MAX

logger = logging.getLogger("apps")

EXACT, SIMILAR, NONE = "exact", "similar", "none"

# The niches our listings use that say what a site is about. "News" and "General" are left
# out: two news sites are not alike just because both publish news.
TOPICS = (
    "AI", "Apps", "Automotive", "Books", "Business", "Career", "Construction", "Crypto", "Culture",
    "Cybersecurity", "Design", "Digital Marketing", "Education", "Entertainment", "Environment",
    "Fashion/Beauty", "Finance", "Food", "Furniture", "Gaming", "Health", "History", "Home & Garden",
    "Insurance", "Jobs", "Legal", "Lifestyle", "Movies", "Music", "Parenting", "Pets",
    "Photography", "Politics", "Programming", "Real Estate", "Religion", "SEO", "Social Media",
    "Software", "Sports", "Technology", "Travel", "Weddings", "3D Models",
)  # fmt: skip
_BY_KEY = {topic.lower(): topic for topic in TOPICS}
MAX_TOPICS = 2
BATCH = 40
MAX_TOKENS = 5000  # the model's hidden thinking counts too
LOCK_SECONDS = 600


def _prompt(domains: list[str]) -> str:
    return (
        "For each website domain, say what the site is mainly about.\n"
        f"Choose one or two topics, the most specific first, only from: {'; '.join(TOPICS)}.\n"
        "Use an empty list when you don't know the site, or when it covers everything "
        "(general news, encyclopedias, big marketplaces).\n"
        'Return ONLY a JSON object like {"example.com": ["Health", "Food"]}.\n\n'
        "Domains:\n" + "\n".join(domains)
    )


def parse_topics(text: str, domains: list[str]) -> dict[str, list[str]]:
    """The reply's topics for the domains we asked about; anything else is dropped."""
    found = re.search(r"\{.*\}", text or "", re.S)
    try:
        data = json.loads(found.group(0)) if found else {}
    except ValueError:
        return {}
    out: dict[str, list[str]] = {}
    for domain in domains:
        topics = data.get(domain)
        if isinstance(topics, list):
            known = [_BY_KEY[str(t).strip().lower()] for t in topics if str(t).strip().lower() in _BY_KEY]
            out[domain] = list(dict.fromkeys(known))[:MAX_TOPICS]
    return out


def label_topics(domains: list[str]) -> None:
    """Ask the model about these domains and save what it knew. Network."""
    from apps.analyzer.models import DomainTopic
    from apps.analyzer.pipeline.model_routing import model_for
    from core.llm.client import ask_llm

    batch = domains[:BATCH]
    text = ask_llm(
        _prompt(batch),
        preferred_provider=model_for("domain_classification"),
        max_tokens=MAX_TOKENS,
        purpose="Domain Topics",
    )
    labels = parse_topics(text, batch)
    if not labels:
        return  # no usable reply: ask again later
    # A site the model skipped is one it doesn't know, so it isn't paid for again.
    DomainTopic.objects.bulk_create(
        [DomainTopic(domain=d, topics=labels.get(d, [])) for d in batch],
        ignore_conflicts=True,
    )


def _label_in_background(run, domains: list[str]) -> None:
    lock = f"gap-match:topics:{run.pk}"
    if not cache.add(lock, 1, LOCK_SECONDS):
        return

    def work() -> None:
        close_old_connections()
        try:
            label_topics(domains)
        except Exception:  # noqa: BLE001 - the sites stay unlabelled and are asked again later
            logger.exception("gap_match: labelling %d domains failed", len(domains))
        finally:
            cache.delete(lock)
            close_old_connections()

    threading.Thread(target=work, daemon=True).start()


def _shelf(gap_domains: set[str]) -> dict[str, list[dict]]:
    """Our listings by topic: those mainly about it first, then by authority. Left out: sites
    AI already cites (they have a row of their own) and sites over the low-spam line."""
    ranked: dict[str, list[tuple]] = {}
    for domain, (product, price) in marketplace.catalogue().items():
        if domain in gap_domains:
            continue
        row = marketplace.listing_row(product, price)
        spam = row["spam_score"]
        if spam is not None and spam > LOW_SPAM_MAX:
            continue
        niches = dict.fromkeys(str(n).strip().lower() for n in row["niches"])
        for place, niche in enumerate(niches):  # a site's first niche is its main one
            rank = (place, spam is None, -(row["authority"] or 0), domain)
            ranked.setdefault(niche, []).append((rank, row))
    return {
        niche: [row for _rank, row in sorted(rows, key=lambda pair: pair[0])]
        for niche, rows in ranked.items()
    }


def pick_similar(topics: list[str], shelf: dict[str, list[dict]], used: Counter) -> dict | None:
    """The best listing sharing the first topic we have stock for, least repeated first."""
    for topic in topics:
        rows = shelf.get(topic.lower())
        if rows:
            pick = min(rows, key=lambda r: used[r["domain"]])  # ties keep the shelf's order
            used[pick["domain"]] += 1
            return pick
    return None


def attach(run, gaps: list) -> None:
    """Set ``match`` (and ``similar``, also beside an exact match) on each gap. A competitor's
    own site gets neither unless we sell it."""
    from apps.analyzer.models import DomainTopic

    for gap in gaps:
        if gap.offer:
            gap.match = EXACT
    open_gaps = [g for g in gaps if g.offer or not g.is_competitor]
    if not open_gaps:
        return
    shelf = _shelf({g.domain for g in gaps})
    if not shelf:
        for gap in open_gaps:
            gap.match = gap.match or NONE
        return
    known = dict(
        DomainTopic.objects.filter(domain__in=[g.domain for g in open_gaps]).values_list("domain", "topics")
    )
    used: Counter = Counter()
    for gap in open_gaps:
        if gap.domain in known:
            gap.similar = pick_similar(known[gap.domain], shelf, used)
            gap.match = gap.match or (SIMILAR if gap.similar else NONE)
    unknown = [g.domain for g in open_gaps if g.domain not in known]
    if unknown:
        _label_in_background(run, unknown)
