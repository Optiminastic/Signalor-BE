"""Which market (country) a brand's AI mentions are measured in. Pure.

Codes are DataForSEO's LLM Mentions locations (checked against its
locations_and_languages list, 2026-11-30). ChatGPT data exists only for the US."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import urlparse


@dataclass(frozen=True)
class Market:
    code: str
    name: str
    location_code: int
    language_code: str


MARKETS: dict[str, Market] = {
    m.code: m
    for m in (
        Market("US", "United States", 2840, "en"),
        Market("GB", "United Kingdom", 2826, "en"),
        Market("CA", "Canada", 2124, "en"),
        Market("AU", "Australia", 2036, "en"),
        Market("IN", "India", 2356, "en"),
        Market("IE", "Ireland", 2372, "en"),
        Market("NZ", "New Zealand", 2554, "en"),
        Market("DE", "Germany", 2276, "de"),
        Market("FR", "France", 2250, "fr"),
        Market("ES", "Spain", 2724, "es"),
        Market("IT", "Italy", 2380, "it"),
        Market("NL", "Netherlands", 2528, "nl"),
    )
}
DEFAULT_MARKET = "US"
# ChatGPT mention data is US English only.
CHATGPT_MARKET = MARKETS["US"]

_TLD_MARKET = {
    "uk": "GB",
    "ca": "CA",
    "au": "AU",
    "in": "IN",
    "ie": "IE",
    "nz": "NZ",
    "de": "DE",
    "fr": "FR",
    "es": "ES",
    "it": "IT",
    "nl": "NL",
    "us": "US",
}
_CURRENCY_MARKET = {"GBP": "GB", "CAD": "CA", "AUD": "AU", "INR": "IN", "NZD": "NZ", "USD": "US"}


def domain_of(url: str) -> str:
    """Bare host for DataForSEO targets: no scheme, no www., lowercase."""
    host = (urlparse(url if "//" in url else f"//{url}").hostname or "").lower()
    return host.removeprefix("www.")


def market_for(*, chosen: str, url: str, currency: str = "") -> Market:
    """The brand's chosen market, else its domain's country, else its currency's, else the US."""
    if chosen in MARKETS:
        return MARKETS[chosen]
    tld = domain_of(url).rsplit(".", 1)[-1]
    code = _TLD_MARKET.get(tld) or _CURRENCY_MARKET.get(currency.upper()) or DEFAULT_MARKET
    return MARKETS[code]
