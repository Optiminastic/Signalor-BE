"""The shape every contact finder returns."""

from __future__ import annotations

from dataclasses import dataclass

# Roles that usually decide on an editorial mention or a listicle inclusion.
PITCH_TITLES = ("editor", "content", "marketing", "communications", "pr", "writer", "journalist", "seo")
TIMEOUT_SECONDS = 15


class FinderError(Exception):
    """The finder couldn't answer: bad key, no credits, rate limit, network."""


@dataclass(frozen=True)
class Candidate:
    """A person a finder suggests contacting.

    ``ref`` identifies them to the finder (Hunter: the email; Apollo: the
    person id). ``email`` is empty when the finder only reveals it on request.
    """

    provider: str
    ref: str
    name: str
    title: str
    email: str
    confidence: str
    # The person's LinkedIn profile when the finder knows it (validated by ``linkedin_or_empty``).
    linkedin_url: str = ""

    def as_dict(self) -> dict:
        return {
            "provider": self.provider,
            "ref": self.ref,
            "name": self.name,
            "title": self.title,
            "email": self.email,
            "confidence": self.confidence,
            "linkedin_url": self.linkedin_url,
        }


LINKEDIN_HOSTS = ("linkedin.com", "www.linkedin.com")


def linkedin_or_empty(value: object) -> str:
    """A LinkedIn profile URL from a finder, only if it really is one (https, linkedin.com)."""
    from urllib.parse import urlparse  # noqa: PLC0415

    if not isinstance(value, str) or not value.strip():
        return ""
    url = value.strip()
    if not url.startswith("http"):
        url = f"https://{url}"
    parsed = urlparse(url)
    return url if parsed.scheme == "https" and parsed.hostname in LINKEDIN_HOSTS else ""
