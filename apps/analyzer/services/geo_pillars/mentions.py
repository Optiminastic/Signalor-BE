"""The pages on other websites that mention the brand, listed from what offsite.py found (pure)."""

from __future__ import annotations

import re
from collections import Counter

from .pages import host, on_platform

MAX_PAGES = 100
MAX_TEXT = 180
WIKIPEDIA, WIKIDATA, REVIEWS, NEWS, OTHER = (
    "Wikipedia",
    "Wikidata",
    "Review sites",
    "News and blogs",
    "Other websites",
)
# Where a page is, by its address. News and blogs are told apart by the lookup itself.
PLACES = {
    WIKIPEDIA: ("wikipedia.org",),
    WIKIDATA: ("wikidata.org",),
    "YouTube": ("youtube.com", "youtu.be"),
    "Reddit": ("reddit.com",),
    "LinkedIn": ("linkedin.com",),
    "Quora": ("quora.com",),
    "Facebook": ("facebook.com",),
    "Instagram": ("instagram.com",),
    "X": ("x.com", "twitter.com"),
}
# Searched for the site's address, because a profile or post links to the site it is about.
SOCIAL = ("Facebook", "Instagram", "X", "LinkedIn", "YouTube")
# Always listed, so a place without the brand shows as missing.
CHECKED = (*PLACES, REVIEWS)
# Independent sites come first, the brand's own social pages last.
ORDER = (
    WIKIPEDIA,
    WIKIDATA,
    NEWS,
    REVIEWS,
    OTHER,
    "Reddit",
    "Quora",
    "YouTube",
    "LinkedIn",
    "Facebook",
    "Instagram",
    "X",
)


def bare(url: str) -> str:
    return re.sub(r"^https?://(www\.|m\.|[a-z]{2}\.)?", "", (url or "").lower()).split("?")[0].rstrip("/")


def hidden(url: str) -> bool:
    """Google sometimes gives its own redirect instead of the page's address."""
    return host(url) == "google.com" and "/goto" in url


def _key(item: dict) -> str:
    if hidden(item["url"]):
        return f"{item['site']} {item['title'].lower()}"
    # A YouTube address without its query is the same for every video.
    return item["url"].lower() if on_platform(item["url"], PLACES["YouTube"]) else bare(item["url"])


def _short(text: object) -> str:
    words = " ".join(str(text or "").split())
    return words if len(words) <= MAX_TEXT else words[: MAX_TEXT - 1].rstrip() + "…"


def place_of(address: str) -> str:
    return next((name for name, sites in PLACES.items() if on_platform(address, sites)), "")


def page(url: str, title: object, text: object = "", place: str = "", *, shown: str = "") -> dict:
    """One listed page. ``shown`` is its site's address when ``url`` is Google's redirect."""
    address = shown or ("" if hidden(url) else url)
    return {
        "url": url,
        "site": host(address) or (PLACES.get(place) or ("",))[0],
        "title": _short(title) or host(address) or place,
        "text": _short(text),
        "place": place_of(address) or place or OTHER,
        "own": False,
    }


def merge(*groups: list[dict]) -> list[dict]:
    """One list without repeats, in ORDER, then in the order found."""
    found: dict[str, dict] = {}
    for item in (i for group in groups for i in group):
        if re.match(r"https?://", item["url"]):
            found.setdefault(_key(item), item)
    return sorted(found.values(), key=lambda i: ORDER.index(i["place"]))[:MAX_PAGES]


def places(pages: list[dict], checked: dict[str, bool]) -> list[dict]:
    """[{place, count}] for every place looked at; ``count`` is None where the check failed.
    News and other websites are listed only when there are any."""
    counts = Counter(item["place"] for item in pages)
    listed = [p for p in ORDER if p in CHECKED or counts[p]]
    return [{"place": p, "count": counts[p] if counts[p] or checked.get(p) else None} for p in listed]
