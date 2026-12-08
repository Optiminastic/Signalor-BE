"""
Reddit and Quora threads: one key per conversation, a clean title, and who it names.

Pure. A thread is found two ways (an AI engine cited it, or Google returned it for a
tracked prompt) and under many URL spellings (old./www./np., ?utm=, /answer/...), so
everything is keyed on the platform's own id: the Reddit post id, the Quora question slug.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..prompt_presence.search import quora_question_slug

PLATFORMS = ("reddit", "quora")
HOSTS = {"reddit": "reddit.com", "quora": "quora.com"}
MIN_NAME_LENGTH = 3

_REDDIT_POST = re.compile(r"reddit\.com/r/([A-Za-z0-9_]+)/comments/([A-Za-z0-9]+)", re.I)
# Google appends the site to titles: "Best printer? : r/3Dprinting", "... - Reddit", "... - Quora".
_TITLE_SUFFIX = re.compile(r"\s*(?::\s*r/[A-Za-z0-9_]+|[-|]\s*(?:reddit|quora)(?:\.com)?)\s*$", re.I)
_QUESTION_START = re.compile(
    r"^(how|what|which|why|when|where|who|is|are|can|could|should|does|do|did|will|would|"
    r"any|anyone|has|have|best|recommend|looking for|need)\b",
    re.I,
)


@dataclass(frozen=True)
class ThreadRef:
    key: str
    url: str
    community: str


def ref(platform: str, url: str) -> ThreadRef | None:
    """The thread a URL belongs to, or None when it isn't a Reddit post / Quora question."""
    if platform == "reddit":
        match = _REDDIT_POST.search(url or "")
        if not match:
            return None
        sub, post_id = match.group(1), match.group(2).lower()
        return ThreadRef(
            f"reddit:{post_id}", f"https://www.reddit.com/r/{sub}/comments/{post_id}/", f"r/{sub}"
        )
    if platform == "quora":
        slug = quora_question_slug(url)
        return ThreadRef(f"quora:{slug.lower()}", f"https://www.quora.com/{slug}", "") if slug else None
    return None


def on_platform(platform: str, domain: str) -> bool:
    """A citation's (www-stripped) domain belongs to the platform, subdomains included."""
    host = HOSTS[platform]
    domain = (domain or "").lower()
    return domain == host or domain.endswith(f".{host}")


def clean_title(title: str) -> str:
    return _TITLE_SUFFIX.sub("", (title or "").strip()).strip()


def is_question(platform: str, title: str) -> bool:
    """Quora pages are questions by definition; a Reddit post is one if it reads like one."""
    if platform == "quora":
        return True
    text = clean_title(title)
    return text.endswith("?") or bool(_QUESTION_START.match(text))


def names_in(text: str, names: list[str]) -> list[str]:
    """Which of ``names`` appear as whole words in ``text`` (case-insensitive), in order."""
    lowered = (text or "").lower()
    return [
        n for n in names if len(n) >= MIN_NAME_LENGTH and re.search(rf"\b{re.escape(n.lower())}\b", lowered)
    ]


@dataclass
class Thread:
    """Everything known about one conversation, merged from citations and search rows."""

    ref: ThreadRef
    title: str = ""
    snippet: str = ""
    engines: set[str] = field(default_factory=set)
    cited_for: set[str] = field(default_factory=set)
    discussed_for: set[str] = field(default_factory=set)
    best_position: int = 999
    mentions_brand: bool = False
    competitors: set[str] = field(default_factory=set)

    def absorb(self, *, title: str, snippet: str, position: int) -> None:
        self.title = self.title or clean_title(title)
        self.snippet = self.snippet or (snippet or "")
        if position:
            self.best_position = min(self.best_position, position)

    def rank(self) -> tuple:
        """Cited by the most engines first, then for the most prompts, then best search spot."""
        return (-len(self.engines), -len(self.cited_for), -len(self.discussed_for), self.best_position)
