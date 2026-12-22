"""What the owner set up for a brand that the analysis must respect: its market and
the competitors to measure.

The market is the first one in the approved brand profile (onboarding's Markets
dropdown). The competitors are the profile's confirmed list, plus ones added later
on the Competitors page, minus ones removed there. An empty list means the owner set
none, and the audit falls back to the brands AI names most.
"""

from __future__ import annotations

from urllib.parse import urlparse

from apps.organizations.models import BrandProfile

from ..models import CompetitorChoice
from ..services.own_brand import brand_key

MAX_TRACKED = 10


def _profile(organization) -> BrandProfile | None:
    if organization is None:
        return None
    return BrandProfile.objects.filter(organization=organization, status=BrandProfile.Status.APPROVED).first()


def market(organization) -> str:
    profile = _profile(organization)
    markets = ((profile.audience or {}).get("target_markets") or []) if profile else []
    first = next((m for m in markets if isinstance(m, str) and m.strip()), "")
    return first.strip()[:60]


def _domain(url: str) -> str:
    text = (url or "").strip()
    if text and "://" not in text:
        text = f"https://{text}"
    return (urlparse(text).hostname or "").lower().removeprefix("www.")


def competitors(organization) -> list[dict]:
    """[{name, domain}] to measure: confirmed in onboarding or added later, not removed."""
    profile = _profile(organization)
    rows = [c for c in (profile.competitors or []) if isinstance(c, dict)] if profile else []
    choices = list(CompetitorChoice.objects.filter(organization=organization)) if organization else []
    removed = {c.key for c in choices if c.choice == CompetitorChoice.Choice.REMOVED}
    rows += [{"name": c.name, "url": c.url} for c in choices if c.choice == CompetitorChoice.Choice.ADDED]
    out, seen = [], set()
    for row in rows:
        name = str(row.get("name") or "").strip()
        key = brand_key(name)
        if not key or key in seen or key in removed:
            continue
        seen.add(key)
        out.append({"name": name[:255], "domain": _domain(str(row.get("url") or ""))})
    return out[:MAX_TRACKED]
