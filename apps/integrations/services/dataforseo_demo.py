"""Made-up backlink data for local development, used only when ``DATAFORSEO_DEMO`` is on.

DataForSEO's Backlinks API is paid per call; this lets the Backlinks pages, their filters
and the links between them be clicked through on a laptop. It builds one consistent,
deterministic data set per domain (links -> anchors, referring domains, pages) and
applies DataForSEO's filter grammar, ordering and paging to it. Never enabled in
production: the setting defaults to off and is read from the environment only.
"""

from __future__ import annotations

import hashlib
import random
from collections import defaultdict

SITES = [
    "yourstory.com",
    "inc42.com",
    "techcrunch.com",
    "medium.com",
    "reddit.com",
    "producthunt.com",
    "lbbonline.com",
    "homegrown.co.in",
    "scoopwhoop.com",
    "dir-listings.net",
    "best-seo-links.site",
    "giftsguide.in",
    "blogspot.com",
    "trustpilot.com",
    "quora.com",
    "designboom.com",
]
ANCHORS = [
    "{brand}",
    "{domain}",
    "custom phone cases",
    "visit website",
    "click here",
    "best gifts in india",
    "",
    "high quality dofollow backlinks da 50 pa 40 premium pbn",
    "https://{domain}/",
    "shop now",
]
PATHS = ["/", "/products/custom-case", "/collections/all", "/blogs/news", "/about", "/old-page"]


def _rng(domain: str) -> random.Random:
    return random.Random(int(hashlib.sha1(domain.encode()).hexdigest()[:8], 16))


def _links(domain: str) -> list[dict]:
    rng = _rng(domain)
    brand = domain.split(".")[0]
    # each domain gets its own size and mix of linking sites, so the comparison and link gaps differ
    sites = rng.sample(SITES, rng.randint(6, len(SITES)))
    out = []
    for i in range(rng.randint(40, 160)):
        site = rng.choice(sites)
        month = rng.randint(1, 12)
        out.append(
            {
                "url_from": f"https://{site}/post-{i}",
                "domain_from": site,
                "page_from_title": f"{site.split('.')[0].title()} article {i}",
                "url_to": f"https://{domain}{rng.choice(PATHS)}",
                "anchor": rng.choice(ANCHORS).format(brand=brand, domain=domain),
                "item_type": "image" if i % 9 == 0 else "anchor",
                "dofollow": i % 4 != 0,
                "attributes": ["nofollow"] if i % 4 == 0 else [],
                "domain_from_rank": (sum(map(ord, site)) % 90) + 5,
                "page_from_rank": rng.randint(0, 60),
                "first_seen": f"2026-{month:02d}-{rng.randint(1, 28):02d} 00:00:00 +00:00",
                "last_seen": "2026-12-01 00:00:00 +00:00",
                "is_new": month >= 11,
                "is_lost": i % 13 == 0,
            }
        )
    return out


def _group(links: list[dict], key: str) -> dict[str, list[dict]]:
    groups: dict[str, list[dict]] = defaultdict(list)
    for link in links:
        groups[link[key]].append(link)
    return groups


def _first(group: list[dict]) -> str:
    return min(link["first_seen"] for link in group)


def _anchors(links: list[dict]) -> list[dict]:
    return [
        {
            "anchor": a,
            "backlinks": len(g),
            "referring_domains": len({x["domain_from"] for x in g}),
            "first_seen": _first(g),
            "lost_date": None,
        }
        for a, g in _group(links, "anchor").items()
    ]


def _domains(links: list[dict]) -> list[dict]:
    return [
        {
            "domain": d,
            "rank": g[0]["domain_from_rank"],
            "backlinks": len(g),
            "referring_pages": len({x["url_from"] for x in g}),
            "backlinks_spam_score": 40 if "seo" in d else 3,
            "first_seen": _first(g),
            "lost_date": None,
        }
        for d, g in _group(links, "domain_from").items()
    ]


def _pages(links: list[dict]) -> list[dict]:
    return [
        {
            "page": p,
            "status_code": 404 if p.endswith("/old-page") else 200,
            "meta": {
                "title": p.rsplit("/", 1)[-1].replace("-", " ").title() or "Home",
                "external_links_count": 4,
                "internal_links_count": 38,
            },
            "page_summary": {"backlinks": len(g), "referring_domains": len({x["domain_from"] for x in g})},
            "fetch_time": "2026-12-01 00:00:00 +00:00",
        }
        for p, g in _group(links, "url_to").items()
    ]


def _get(item: dict, field: str):
    for part in field.split("."):
        item = (item or {}).get(part) if isinstance(item, dict) else None
    return item


def _match(item: dict, cond: list) -> bool:
    field, op, value = cond
    actual = _get(item, field)
    if op == "=":
        return actual == value
    if op == "like":
        return value.strip("%").lower() in str(actual or "").lower()
    if actual is None:
        return False
    return actual >= value if op == ">=" else actual <= value


def _apply(items: list[dict], task: dict) -> tuple[list[dict], int]:
    conds = [c for c in task.get("filters") or [] if isinstance(c, list)]
    rows = [i for i in items if all(_match(i, c) for c in conds)]
    for order in reversed(task.get("order_by") or []):
        field, direction = order.rsplit(",", 1)
        rows.sort(key=lambda r, f=field: _get(r, f) or 0, reverse=direction == "desc")
    offset = int(task.get("offset") or 0)
    return rows[offset : offset + int(task.get("limit") or 100)], len(rows)


def rows(domain: str, path: str, task: dict) -> tuple[list[dict], int]:
    links = _links(domain)
    if path.endswith("/backlinks/live"):
        status = task.get("backlinks_status_type", "live")
        links = [x for x in links if x["is_lost"] == (status == "lost")]
        if task.get("mode") == "one_per_domain":
            links = [g[0] for g in _group(links, "domain_from").values()]
        return _apply(links, task)
    links = [x for x in links if not x["is_lost"]]  # the aggregates count live links
    build = {"anchors": _anchors, "referring_domains": _domains, "domain_pages": _pages}
    kind = path.split("/")[-2]
    return _apply(build[kind](links), task)


def summary(domain: str) -> dict:
    links = _links(domain)
    nofollow = sum(1 for x in links if not x["dofollow"])
    images = sum(1 for x in links if x["item_type"] == "image")
    return {
        "referring_domains": len(_domains(links)),
        "backlinks": len(links),
        "rank": 20 + len(domain) % 30,
        "referring_pages": len(links),
        "referring_ips": len(_domains(links)) - 2,
        "broken_backlinks": 3,
        "broken_pages": 1,
        "backlinks_spam_score": 8,
        "info": {"target_spam_score": 5},
        "referring_links_types": {"anchor": len(links) - images, "image": images},
        "referring_links_attributes": {"nofollow": nofollow},
    }


def history(domain: str) -> list[dict]:
    rng = _rng(domain)
    total = len(_domains(_links(domain)))
    return [
        {
            "date": f"2026-{m:02d}-01 00:00:00 +00:00",
            "referring_domains": max(total - (12 - m) * rng.randint(0, 2), 1),
            "backlinks": 40 + m * 3,
            "rank": 20 + len(domain) % 30 - (12 - m) // 4,
            "new_backlinks": rng.randint(0, 8),
            "lost_backlinks": rng.randint(0, 4),
            "new_referring_domains": rng.randint(0, 3),
            "lost_referring_domains": rng.randint(0, 2),
        }
        for m in range(1, 13)
    ]


def intersection(targets: list[str], exclude: list[str]) -> list[dict]:
    mine = {x["domain_from"] for d in exclude for x in _links(d)}
    out = []
    for site in SITES:
        entry = {}
        for i, t in enumerate(targets):
            hits = [x for x in _links(t) if x["domain_from"] == site]
            if hits:
                entry[str(i + 1)] = {
                    "domain": site,
                    "rank": hits[0]["domain_from_rank"],
                    "backlinks": len(hits),
                }
        if entry and site not in mine:
            out.append({"domain_intersection": entry})
    return out
