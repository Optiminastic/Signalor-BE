"""What the rest of the web says about the brand: mentions, knowledge panel, review ratings.

Every number comes from a page a search returned; nothing is guessed. ``None`` always means
"could not be checked" (no key, no credit, a failed call) and never scores as zero.

A brand name can also be an ordinary word or another company's name, so a result counts only
when it is clearly about this brand (see ``Brand.names``)."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

import requests
from django.conf import settings

from core.llm import serper

from . import mentions
from .pages import PLATFORMS, host, on_platform

logger = logging.getLogger("apps")

RESULTS = 10
MENTION_ROWS = 100
# Sites below this DataForSEO rank (0-1000) are mostly copied shop spam: counted, never listed.
LISTED_RANK = 200
TIMEOUT = 10
WIKIDATA = "https://www.wikidata.org/w/api.php"
WIKIDATA_WEBSITE = "P856"
USER_AGENT = "SignalorBot/1.0 (+https://signalor.ai)"
PEOPLE_LIST = re.compile(r"^\W*\d[\d,.]*\+?\W.*[\"'“„‘]")
STATED_RATING = re.compile(r"([0-5]\.\d) (?:out )?of 5(?:.{0,30}?([\d,]+) reviews)?", re.I)
LEGAL = re.compile(r"[\s,]+(pvt|private|ltd|limited|llc|llp|inc|corp|corporation|gmbh)\b.*$", re.I)
# Platforms where other people talk about brands. Instagram and Facebook posts aren't searchable.
MENTION_SITES = {
    "YouTube": ("youtube.com",),
    "Reddit": ("reddit.com",),
    "LinkedIn": ("linkedin.com",),
    "Quora": ("quora.com",),
    "Review sites": (
        "trustpilot.com",
        "g2.com",
        "capterra.com",
        "tripadvisor.com",
        "mouthshut.com",
        "yelp.com",
        "judge.me",
    ),
}
COMMON_WORDS = frozenset(
    "about best from have home here more official online page shop site store that the their this welcome "
    "what with your buy get free new india world company brand products services "
    # question words, for when the buyer prompts say what the brand does
    "which when where should does could would need want good there they them these those using much many "
    "most more like between without under than then also some looking recommend".split()
)


def squash(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


@dataclass(frozen=True)
class Brand:
    name: str
    domain: str  # bare host
    context: frozenset[str] = frozenset()  # words from the homepage: what the brand is about
    profiles: tuple[str, ...] = ()  # its own profile addresses

    def names(self, text: str) -> bool:
        """Is this text clearly about the brand? Its site's address always is. Otherwise its
        name must be there as whole words and, for a one-word name, a word of what it does."""
        low = (text or "").lower()
        if self.domain and self.domain in low:
            return True
        words = re.findall(r"[a-z0-9]+", self.name.lower())
        if not words or not re.search(r"\b" + r"[\W_]*".join(map(re.escape, words)) + r"\b", low):
            return False
        return len(words) > 1 or bool(self.context & set(re.findall(r"[a-z0-9]+", low)))

    def owns(self, url: str) -> bool:
        """The brand's own site, or a page of one of its own profiles."""
        if host(url) == self.domain or host(url).endswith(f".{self.domain}"):
            return True
        found = mentions.bare(url)
        return any(found == p or found.startswith(f"{p}/") for p in map(mentions.bare, self.profiles))


def written_name(name: str, stated: list[str]) -> str:
    """The brand's name as people write it. Many are saved as one word ("Theprintstore"), so the
    site's own markup is used when it spells the same name out ("The Print Store India")."""
    if " " in name.strip():
        return name.strip()
    for full in stated:
        words = LEGAL.sub("", full.strip()).split()
        if any(squash("".join(words[:n])) == squash(name) for n in range(2, len(words) + 1)):
            return " ".join(words)
    return name.strip()


def context_words(text: str, name: str) -> frozenset[str]:
    own = set(re.findall(r"[a-z0-9]+", name.lower()))
    words = {w for w in re.findall(r"[a-z0-9]+", text.lower()) if len(w) > 3}
    return frozenset(words - own - COMMON_WORDS)


@dataclass
class Offsite:
    brand: str = ""  # the name that was looked up
    sites: int | None = None  # websites that mention the brand
    editorial: int | None = None  # of the sites looked at, news and blogs
    panel: bool | None = None  # Google knowledge panel
    wikidata: bool | None = None
    wikipedia: bool | None = None
    rating: float | None = None  # best-known review rating, out of 5
    rating_source: str = ""
    platforms: dict[str, int | None] = field(default_factory=dict)  # platform -> results by others
    pages: list[dict] = field(default_factory=list)  # pages that mention the brand
    unlisted: list[str] = field(default_factory=list)  # platforms whose search failed


def web_mentions(brand: Brand) -> tuple[int, int, list[dict]] | None:
    """(websites that mention the brand, how many of the ones looked at are news or blogs, their pages)."""
    if settings.DEBUG and getattr(settings, "DATAFORSEO_DEMO", False):
        return None  # made-up local numbers must never become a score
    if not (settings.DATAFORSEO_LOGIN and settings.DATAFORSEO_PASSWORD):
        return None
    from apps.integrations.services.dataforseo import post_live

    task = {
        "keyword": '"' + brand.name.replace('"', "") + '"',
        "search_mode": "one_per_domain",
        "order_by": ["domain_rank,desc"],
        "limit": MENTION_ROWS,
    }
    try:
        # One try only: every retry is billed again.
        body = post_live("/content_analysis/search/live", [task], timeout=60, max_retries=0)
        result = ((body.get("tasks") or [{}])[0].get("result") or [{}])[0] or {}
    except Exception as exc:
        logger.warning("geo pillars: web mentions lookup failed for %s: %s", brand.domain, exc)
        return None
    # Spam sites copy one page onto many addresses: a copied page counts once.
    items = {_page_key(i): i for i in result.get("items") or []}
    copies = len(result.get("items") or []) - len(items)
    others = [i for i in items.values() if not brand.owns(i.get("url") or "")]
    about = [i for i in others if brand.names(_mention_text(i))]
    if not others:
        return 0, 0, []
    # The lookup counts every page with the words; keep the share that is about this brand.
    total = max(int(result.get("total_count") or 0) - copies, len(others))
    editorial = [i for i in about if {"news", "blogs"} & set(i.get("page_types") or [])]
    trusted = [i for i in about if (i.get("domain_rank") or 0) >= LISTED_RANK]
    listed = [_mention_page(i, mentions.NEWS if i in editorial else "") for i in trusted]
    return round(total * len(about) / len(others)), len({i.get("main_domain") for i in editorial}), listed


def _mention_page(item: dict, place: str) -> dict:
    info, url = item.get("content_info") or {}, item.get("url") or ""
    if on_platform(url, MENTION_SITES["Review sites"]):
        place = mentions.REVIEWS
    return mentions.page(url, info.get("title") or info.get("main_title"), info.get("snippet"), place)


def _page_key(item: dict) -> str:
    info = item.get("content_info") or {}
    return squash(f"{info.get('title') or ''} {str(info.get('snippet') or '')[:80]}") or str(item.get("url"))


def _mention_text(item: dict) -> str:
    info = item.get("content_info") or {}
    return " ".join(str(info.get(k) or "") for k in ("title", "main_title", "snippet"))


def _organic(data: dict | None) -> list[dict]:
    return list((data or {}).get("organic") or [])


def _youtube(brand: Brand) -> tuple[int, list[dict]] | None:
    """Videos about the brand posted by other channels."""
    data = serper.videos(f'"{brand.name}" review', num=RESULTS)
    if data is None:
        return None
    rows = [r for r in data.get("videos") or [] if r.get("source") == "YouTube" and brand.names(_shown(r))]
    return len([r for r in rows if _by_others(r, brand)]), rows


def _same_name(name: str, brand: Brand) -> bool:
    """Is this the brand's own channel or page? "Zerodha Varsity" is Zerodha's too."""
    return squash(name).startswith(squash(brand.name))


def _shown(row: dict) -> str:
    return f"{row.get('title', '')} {row.get('snippet', '')}"


def _by_others(row: dict, brand: Brand) -> bool:
    link, title = row.get("link") or "", row.get("title") or ""
    if row.get("source") == "YouTube":  # a video result, which names its channel
        return bool(row.get("channel")) and not _same_name(row["channel"], brand)
    if brand.owns(link) or squash(title) == squash(brand.name):
        return False
    # Staff profiles and LinkedIn's "40+ profiles" lists name an employer; nobody is talking about it.
    return not (re.search(r"linkedin\.com/(in|pub)/", link) or PEOPLE_LIST.search(title))


def platform_results(platform: str, brand: Brand) -> tuple[int, list[dict]] | None:
    """(pages by others about the brand on this platform, every matching row)."""
    if platform == "YouTube":
        return _youtube(brand)
    sites = " OR ".join(f"site:{d}" for d in MENTION_SITES[platform])
    data = serper.search(f'"{brand.name}" ({sites})', num=RESULTS)
    if data is None:
        return None
    # The search is limited to these sites, so a hidden address is on one of them too, unless
    # Google dropped the limit, which pages from elsewhere give away.
    found = _organic(data)
    seen = [r.get("link") or "" for r in found if not mentions.hidden(r.get("link") or "")]
    limited = all(on_platform(u, MENTION_SITES[platform]) for u in seen)
    rows = [
        r
        for r in found
        if (
            limited
            and mentions.hidden(r.get("link") or "")
            or on_platform(r.get("link") or "", MENTION_SITES[platform])
        )
        and brand.names(_shown(r))
    ]
    return len([r for r in rows if _by_others(r, brand)]), rows


def _pages(rows: list[dict], brand: Brand, place: str = "") -> list[dict]:
    """The results as listed pages, leaving out the brand's own site and staff lists. ``place`` is
    where the search was limited to; without it, a redirect that names no site is dropped."""
    found = []
    for row in rows:
        item = _result_page(row, place)
        if not item["site"] or PEOPLE_LIST.search(row.get("title") or "") or _own_site(item, brand):
            continue
        found.append(item)
    return [{**i, "own": _own_profile(i, brand)} for i in found]


def _result_page(row: dict, place: str) -> dict:
    url, shown = row.get("link") or "", ""
    if mentions.hidden(url):
        # "https://www.zoominfo.com > Abhay-Swamy" on an ordinary page, "7K+ followers" on social.
        stated = (row.get("displayedLink") or "").split(" ")[0]
        shown = stated if stated.startswith("http") else ""
        if not shown and not place:
            return {"site": ""}
    if on_platform(shown or url, MENTION_SITES["Review sites"]):
        place = mentions.REVIEWS
    return mentions.page(url, row.get("title"), row.get("snippet"), place, shown=shown)


def _own_site(item: dict, brand: Brand) -> bool:
    return item["site"] == brand.domain or item["site"].endswith(f".{brand.domain}")


def _own_profile(item: dict, brand: Brand) -> bool:
    """One of the brand's own profiles, by its address or, on social sites, by its name."""
    if brand.owns(item["url"]):
        return True
    # A profile is titled "Name" or "Name (@handle)"; "Name Review" is somebody else's.
    title, _, handle = item["title"].partition("(@")
    names = {squash(brand.name), squash(brand.domain.split(".")[0])} - {""}
    known = squash(title) in names or bool(handle) and any(squash(title).startswith(n) for n in names)
    return item["place"] in mentions.SOCIAL and known


def linked_from(brand: Brand, place: str = "") -> list[dict] | None:
    """Pages elsewhere that give the brand's web address, on one platform or anywhere. An address
    has no namesakes, unlike a name."""
    where = f"site:{mentions.PLACES[place][0]}" if place else f"-site:{brand.domain}"
    data = serper.search(f'"{brand.domain}" {where}', num=RESULTS)
    if data is None:
        return None
    rows = [r for r in _organic(data) if brand.names(_shown(r))]
    if place:
        # Pages from elsewhere mean Google dropped the limit, so a redirect could lead anywhere.
        site = mentions.PLACES[place]
        away = [r for r in rows if not mentions.hidden(r["link"]) and not on_platform(r["link"], site)]
        rows = [r for r in rows if r not in away and not (away and mentions.hidden(r["link"]))]
    return _pages(rows, brand, place)


def knowledge_panel(brand: Brand) -> tuple[bool, float | None, list[dict], list[dict]] | None:
    """(does Google show a panel for this brand, its Google rating, review pages also found,
    every page by others in the results)."""
    data = serper.search(brand.name, num=RESULTS)
    if data is None:
        return None
    panel, rows = data.get("knowledgeGraph") or {}, _organic(data)
    site = host(panel.get("website") or "")
    # Without a website on the panel, it is this brand's when Google also ranks its site first.
    first = bool(rows) and brand.owns(rows[0].get("link") or "")
    same = squash(panel.get("title") or "") == squash(brand.name) and first
    ours = bool(panel.get("title")) and (site == brand.domain if site else same)
    listed = MENTION_SITES["Review sites"]
    reviews = [r for r in rows if on_platform(r.get("link") or "", listed) and brand.names(_shown(r))]
    named = _pages([r for r in rows if brand.names(_shown(r))], brand)
    return ours, _number(panel.get("rating")) if ours else None, reviews, named


def _number(value: object) -> float | None:
    try:
        return float(str(value))
    except ValueError:
        return None


def _review_rating(rows: list[dict]) -> tuple[float, str] | None:
    """The rating with the most reviews behind it."""
    known: list[tuple[float, float, str]] = []  # (reviews, rating, site)
    for row in rows:
        stated = STATED_RATING.search(row.get("snippet") or "")
        rating = _number(row.get("rating")) or (float(stated.group(1)) if stated else None)
        count = _number(row.get("ratingCount")) or _number(
            ((stated and stated.group(2)) or "").replace(",", "")
        )
        site = "a review site" if mentions.hidden(row.get("link") or "") else host(row.get("link") or "")
        if rating and rating <= 5:
            known.append((count or 0, rating, site))
    if not known:
        return None
    _, rating, site = max(known)
    return rating, site


def wikidata(brand: Brand) -> tuple[bool, bool, list[dict]] | None:
    """(is the brand on Wikidata, does it have a Wikipedia article, those pages). Matched by its
    official website, so a namesake never counts."""
    try:
        found = _wikidata({"action": "wbsearchentities", "search": brand.name, "language": "en", "limit": 10})
        ids = [i["id"] for i in found.get("search") or []]
        if not ids:
            return False, False, []
        wanted = {"ids": "|".join(ids), "props": "claims|sitelinks/urls"}
        items = _wikidata({"action": "wbgetentities", **wanted})
    except (requests.RequestException, ValueError, KeyError) as exc:
        logger.warning("geo pillars: Wikidata lookup failed: %s", exc)
        return None
    for key, item in (items.get("entities") or {}).items():
        for claim in (item.get("claims") or {}).get(WIKIDATA_WEBSITE) or []:
            site = ((claim.get("mainsnak") or {}).get("datavalue") or {}).get("value") or ""
            if host(str(site)) == brand.domain:
                links = item.get("sitelinks") or {}
                wikis = {k: v for k, v in links.items() if k.endswith("wiki") and k != "commonswiki"}
                return True, bool(wikis), _wiki_pages(key, wikis, brand)
    return False, False, []


def _wiki_pages(key: str, wikis: dict[str, dict], brand: Brand) -> list[dict]:
    """The Wikidata entry and one article: the English one when there is one."""
    found = [mentions.page(f"https://www.wikidata.org/wiki/{key}", brand.name)]
    article = wikis.get("enwiki") or next(iter(wikis.values()), {})
    if article.get("url"):
        found.append(mentions.page(article["url"], article.get("title")))
    return found


def _wikidata(params: dict) -> dict:
    reply = requests.get(
        WIKIDATA, params={**params, "format": "json"}, headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT
    )
    reply.raise_for_status()
    return reply.json()


def collect(brand: Brand) -> Offsite:
    """Every outside signal, asked side by side."""
    jobs: dict[str, Callable[[], object]] = {
        "mentions": lambda: web_mentions(brand),
        "panel": lambda: knowledge_panel(brand),
        "wikidata": lambda: wikidata(brand),
        "links": lambda: linked_from(brand),
        **{name: (lambda n=name: platform_results(n, brand)) for name in MENTION_SITES},
        **{f"{name} links": (lambda n=name: linked_from(brand, n)) for name in mentions.SOCIAL},
    }
    with ThreadPoolExecutor(len(jobs)) as pool:
        futures = {name: pool.submit(job) for name, job in jobs.items()}
        found: dict = {name: future.result() for name, future in futures.items()}
    out = Offsite(brand=brand.name, platforms={n: found[n][0] if found[n] else None for n in MENTION_SITES})
    out.sites, out.editorial, web = found["mentions"] or (None, None, [])
    out.wikidata, out.wikipedia, wiki = found["wikidata"] or (None, None, [])
    named = found["panel"][3] if found["panel"] else []
    social = [_pages(found[n][1], brand, n) for n in MENTION_SITES if found[n]]
    links = [found[k] or [] for k in ("links", *(f"{n} links" for n in mentions.SOCIAL))]
    out.pages = mentions.merge(wiki, *links, *social, named, web)
    out.unlisted = [n for n in mentions.SOCIAL if found[f"{n} links"] is None]
    google, reviews = None, found["Review sites"][1] if found["Review sites"] else []
    if found["panel"]:
        out.panel, google, more, _ = found["panel"]
        reviews = [*reviews, *more]
        if out.platforms["Review sites"] is not None:
            out.platforms["Review sites"] = max(out.platforms["Review sites"], len(more))
    review = _review_rating(reviews)
    if review:
        out.rating, out.rating_source = review
    elif google:
        out.rating, out.rating_source = google, "Google"
    return out


def own_profiles(urls: list[str]) -> tuple[str, ...]:
    """The brand's profile addresses among the links on its own site."""
    domains = tuple(d for names in PLATFORMS.values() for d in names)
    return tuple(
        dict.fromkeys(u for u in urls if on_platform(u, domains) and len(mentions.bare(u).split("/")) > 1)
    )
