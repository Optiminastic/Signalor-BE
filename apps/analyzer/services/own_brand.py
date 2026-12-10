"""Telling the brand apart from its competitors.

AI often calls a brand by its site's name ("The 3D Printing Store" for "The 3D Printing
Store India" at the3dprintingstore.in), so a name check alone lets the brand into its own
competitor list. A player is the brand when its name matches the brand's name or site
name, or when its site is the brand's site or a subdomain of it.
"""

from __future__ import annotations

import re

from .domain_categories import normalize


def brand_key(name: str) -> str:
    """One key per brand however it is spelled ("Otterly.AI", "OtterlyAI" -> "otterly")."""
    key = re.sub(r"[^a-z0-9]", "", (name or "").lower())
    return key[:-2] if key.endswith("ai") and len(key) > 4 else key


def is_own_site(site: str, brand_site: str) -> bool:
    """``site`` is the brand's site or one of its subdomains (URLs or bare domains)."""
    host, own = normalize(site or ""), normalize(brand_site or "")
    return bool(host and own) and (host == own or host.endswith(f".{own}"))


def is_own_brand(name: str, site: str, brand_name: str, brand_site: str) -> bool:
    """The player (name, site) is the brand itself."""
    own_site = normalize(brand_site or "")
    own_keys = {k for k in (brand_key(brand_name), brand_key(own_site.split(".")[0])) if k}
    return brand_key(name) in own_keys or is_own_site(site, own_site)


def without_brand(leaderboard: list[dict]) -> list[dict]:
    """A Site Audit leaderboard with the brand listed once: rivals that are the brand go."""
    you = next((p for p in leaderboard if p.get("is_you")), None)
    if you is None:
        return leaderboard
    name, site = you.get("name") or "", you.get("domain") or ""
    return [
        p
        for p in leaderboard
        if p.get("is_you") or not is_own_brand(p.get("name") or "", p.get("domain") or "", name, site)
    ]
