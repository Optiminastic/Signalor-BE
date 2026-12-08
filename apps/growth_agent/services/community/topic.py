"""
Topic words: what a Social thread has to be about to count for this brand.

A brand that prints T-shirts only cares about threads on screen printing, tees,
merch...; a broad tracked prompt can still pull in threads about anything. Matching
is on the title and Google's snippet, word-start and case-insensitive, with hyphens
read as spaces ("screen-printed" matches "screen print"). No words means no filter.
"""

from __future__ import annotations

import re

from apps.organizations.models import Organization

from ...models import CommunityTopic

MAX_WORDS = 30
MAX_WORD_LENGTH = 40


def _normal(text: str) -> str:
    return re.sub(r"[\s\-_/]+", " ", (text or "").lower()).strip()


def clean(words: list[str]) -> list[str]:
    """Trimmed, lower-cased, de-duplicated, bounded. Pure."""
    out: list[str] = []
    for word in words or []:
        w = _normal(str(word))[:MAX_WORD_LENGTH]
        if w and w not in out:
            out.append(w)
    return out[:MAX_WORDS]


def matches(words: list[str], text: str) -> bool:
    """True when ``text`` mentions any word (or there are no words). Pure."""
    if not words:
        return True
    haystack = _normal(text)
    return any(re.search(rf"(?<![a-z0-9]){re.escape(_normal(w))}", haystack) for w in words)


def words_for(organization: Organization) -> list[str]:
    topic = CommunityTopic.objects.filter(organization=organization).first()
    return list(topic.words) if topic else []


def save(organization: Organization, words: list[str], actor_email: str) -> list[str]:
    cleaned = clean(words)
    CommunityTopic.objects.update_or_create(
        organization=organization, defaults={"words": cleaned, "updated_by_email": actor_email}
    )
    return cleaned


MAX_FACTS_CHARS = 3000


def facts_for(organization: Organization) -> str:
    """The owner's "Business facts for replies", or ''."""
    topic = CommunityTopic.objects.filter(organization=organization).first()
    return topic.reply_facts if topic else ""


def save_facts(organization: Organization, facts: str, actor_email: str) -> str:
    cleaned = (facts or "").strip()[:MAX_FACTS_CHARS]
    CommunityTopic.objects.update_or_create(
        organization=organization, defaults={"reply_facts": cleaned, "updated_by_email": actor_email}
    )
    return cleaned
