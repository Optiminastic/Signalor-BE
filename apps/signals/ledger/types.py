"""The shape every ledger source is mapped into. Pure: no Django."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from urllib.parse import urlparse


class Kind(StrEnum):
    SATELLITE_ARTICLE = "satellite_article"
    GUEST_POST = "guest_post"
    OUTREACH = "outreach"
    SOCIAL_POST = "social_post"
    LISTING = "listing"
    CONTENT = "content"
    SCHEMA_FIX = "schema_fix"
    TECHNICAL_FIX = "technical_fix"


class Actor(StrEnum):
    SIGNALOR = "signalor"
    CLIENT = "client"


class Result(StrEnum):
    """How sure we are an action caused its result (see the Signals epic).

    ``direct`` comes from tracked visits; the outcome engine (``outcomes.py``) gives
    fixes and content ``likely``, ``mixed`` or ``flat``.
    """

    DIRECT = "direct"
    LIKELY = "likely"
    MIXED = "mixed"
    WAITING = "waiting"
    FLAT = "flat"  # measured, and nothing moved
    UNKNOWN = "unknown"


STAGE_KEYS: tuple[str, ...] = ("live", "crawled", "indexed", "cited")

# Kinds that put a link to the brand on someone else's site.
BACKLINK_KINDS = frozenset({Kind.SATELLITE_ARTICLE, Kind.GUEST_POST, Kind.OUTREACH})


@dataclass(frozen=True)
class LedgerAction:
    """One action, as every source reports it."""

    source: str
    source_id: int
    kind: Kind
    title: str
    actor: Actor
    status: str
    at: datetime
    # When the action went live; None while it hasn't (an open PR, say).
    live_at: datetime | None
    live_detail: str | None = None
    target_url: str = ""
    evidence_url: str = ""

    @property
    def id(self) -> str:
        """Stable across requests: the outcome engine keys its results on it."""
        return f"{self.source}:{self.source_id}"

    @property
    def placed_on(self) -> str:
        """The site a backlink lives on, from where it was published."""
        if self.kind not in BACKLINK_KINDS or not self.evidence_url:
            return ""
        return host_of(self.evidence_url)


def host_of(url: str) -> str:
    """ "https://www.example.com/x" -> "example.com"; "" when there's no host."""
    host = urlparse(url or "").netloc.lower()
    return host.removeprefix("www.")
