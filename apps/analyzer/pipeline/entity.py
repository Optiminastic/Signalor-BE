import logging
import re
from urllib.parse import urlparse

import requests

logger = logging.getLogger("apps")

SOCIAL_DOMAINS = {
    "linkedin.com",
    "twitter.com",
    "x.com",
    "facebook.com",
    "instagram.com",
    "youtube.com",
    "github.com",
    "tiktok.com",
}

COMMUNITY_DOMAINS = {
    "reddit.com": "reddit",
}

WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"


def _check_wikipedia(brand_name: str) -> bool:
    try:
        resp = requests.get(
            WIKIPEDIA_API,
            params={
                "action": "query",
                "list": "search",
                "srsearch": brand_name,
                "srlimit": 3,
                "format": "json",
            },
            timeout=5,
        )
        if resp.status_code == 200:
            data = resp.json()
            results = data.get("query", {}).get("search", [])
            for r in results:
                title_lower = r.get("title", "").lower()
                snippet_lower = r.get("snippet", "").lower()
                if brand_name.lower() in title_lower:
                    # Skip disambiguation pages
                    if "(disambiguation)" in title_lower:
                        continue
                    # Skip if snippet is clearly about something else
                    if snippet_lower and len(snippet_lower) > 10:
                        return True
                    elif not snippet_lower:
                        return True
    except Exception as exc:
        logger.warning("Wikipedia check failed for %s: %s", brand_name, exc)
    return False


def _search_available() -> bool:
    """Real search backend (Serper) available? Entity authority is measured, not guessed."""
    from core.llm import serper

    return serper.is_configured()


def _brand_search_signals(brand_name: str, own_domain: str = "") -> tuple[bool | None, int | None]:
    """One real Google search -> (has_knowledge_panel, third_party_mention_count).

    Epic 8: these two signals used to be produced by asking an LLM whether a brand "has a
    Google Knowledge Panel" and to "rate 0-10 how often it is mentioned" -- facts no model
    can know, yet they were worth up to 50 entity points. Both now come from observed
    Serper data, and a single search yields both (``knowledgeGraph`` + ``organic``), so a
    brand costs one search rather than two.

    Returns ``(None, None)`` when Serper is unavailable: **unknown**, never guessed. The
    caller must award no points for an unknown.
    """
    from core.llm import serper

    data = serper.search(brand_name, num=10)
    if data is None:
        return None, None

    has_panel = bool((data.get("knowledgeGraph") or {}).get("title"))

    own = (own_domain or "").lower().removeprefix("www.")
    brand_lower = (brand_name or "").lower()
    mentions = 0
    for item in (data.get("organic") or [])[:10]:
        host = urlparse(item.get("link") or "").netloc.lower().removeprefix("www.")
        if not host or (own and (host == own or host.endswith("." + own))):
            continue  # the brand's own site is not a third-party mention
        blob = f"{item.get('title', '')} {item.get('snippet', '')}".lower()
        if brand_lower and brand_lower in blob:
            mentions += 1
    return has_panel, mentions


def _static_entity_signals(soup, crawl_url: str) -> tuple[float, dict]:
    """Score entity authority using only static HTML signals (no LLM needed)."""
    details = {}
    score = 0.0

    # Social media links (15 pts — boosted since we can't use Gemini)
    social_links = []
    for a in soup.find_all("a", href=True):
        href = a["href"]
        try:
            domain = urlparse(href).netloc.lower()
            for sd in SOCIAL_DOMAINS:
                if domain.endswith(sd):
                    social_links.append(sd)
                    break
        except Exception:
            continue
    unique_socials = set(social_links)
    details["social_profiles"] = list(unique_socials)
    details["social_count"] = len(unique_socials)
    if len(unique_socials) >= 3:
        score += 15
    elif len(unique_socials) >= 2:
        score += 10
    elif len(unique_socials) == 1:
        score += 5

    # Organization schema present (10 pts)
    import json as json_mod

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json_mod.loads(script.string or "")
            schemas = data if isinstance(data, list) else [data]
            for s in schemas:
                types = s.get("@type", "")
                if isinstance(types, str):
                    types = [types]
                if "Organization" in types:
                    score += 10
                    details["org_schema_present"] = True
                    # Check sameAs (social links in schema)
                    same_as = s.get("sameAs", [])
                    if same_as:
                        score += 5
                        details["schema_same_as"] = len(same_as) if isinstance(same_as, list) else 1
                    break
                # Also check @graph
                for item in s.get("@graph", []):
                    if isinstance(item, dict):
                        t = item.get("@type", "")
                        if t == "Organization" or (isinstance(t, list) and "Organization" in t):
                            score += 10
                            details["org_schema_present"] = True
                            same_as = item.get("sameAs", [])
                            if same_as:
                                score += 5
                                details["schema_same_as"] = len(same_as) if isinstance(same_as, list) else 1
                            break
        except (json_mod.JSONDecodeError, TypeError):
            continue

    # Contact info present (10 pts)
    contact_patterns = [
        r"contact",
        r"email",
        r"phone",
        r"tel:",
        r"mailto:",
    ]
    html_lower = str(soup).lower()
    contact_found = sum(1 for p in contact_patterns if p in html_lower)
    if contact_found >= 2:
        score += 10
        details["contact_info"] = True
    else:
        details["contact_info"] = False

    # Domain legitimacy (10 pts)
    domain = urlparse(crawl_url).netloc.replace("www.", "")
    details["domain"] = domain
    # Check: not an IP address, has a recognized TLD, reasonable length
    is_ip = bool(re.match(r"^\d{1,3}(\.\d{1,3}){3}$", domain))
    parts = domain.split(".")
    has_tld = len(parts) >= 2 and 2 <= len(parts[-1]) <= 6
    reasonable_length = len(domain) <= 50
    domain_ok = not is_ip and has_tld and reasonable_length
    details["domain_legitimate"] = domain_ok
    if domain_ok:
        score += 10

    return score, details
