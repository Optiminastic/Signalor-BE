"""What a person chooses for an article: one schema shared by templates and single articles.

The groups match the article setup form (Content, Knowledge, Formatting, Structure,
Linking, Images, Translate, Videos). Every field has a default, so an empty object
is a valid article, and unknown keys are rejected so a typo never silently does nothing.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from ..url_guard import SSRFValidationError, validate_public_url

ArticleType = Literal["blog_post", "guide", "how_to", "listicle", "comparison", "case_study", "news"]
Length = Literal["short", "medium", "long"]
Tone = Literal["professional", "friendly", "conversational", "authoritative", "playful"]

# Body words to aim for (TL;DR, intro and FAQ come on top).
LENGTH_WORDS = {"short": 800, "medium": 1400, "long": 2200}
LANGUAGES = {
    "en": "English",
    "es": "Spanish",
    "fr": "French",
    "de": "German",
    "it": "Italian",
    "pt": "Portuguese",
    "nl": "Dutch",
    "hi": "Hindi",
    "ja": "Japanese",
    "ar": "Arabic",
}
MAX_REQUIRED_LINKS = 10
MAX_TRANSLATIONS = 3
MAX_IN_ARTICLE_IMAGES = 4
NOTES_MAX = 4000


class _Group(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ContentSettings(_Group):
    article_type: ArticleType = "blog_post"
    tone: Tone = "professional"
    length: Length = "medium"
    audience: str = Field(default="", max_length=200)
    language: str = "en"
    point_of_view: Literal["we", "you", "neutral"] = "we"

    @field_validator("language")
    @classmethod
    def _known_language(cls, value: str) -> str:
        if value not in LANGUAGES:
            raise ValueError(f"Unsupported language: {value}.")
        return value


class KnowledgeSettings(_Group):
    """The brand profile and the brand's own site are always used; notes add to them."""

    notes: str = Field(default="", max_length=NOTES_MAX)


class FormattingSettings(_Group):
    tables: bool = True
    quotes: bool = True
    lists: bool = True


class StructureSettings(_Group):
    key_takeaways: bool = True
    conclusion: bool = True
    faqs: bool = True
    cta_url: str = Field(default="", max_length=500)
    cta_text: str = Field(default="", max_length=120)

    @field_validator("cta_url")
    @classmethod
    def _public_cta(cls, value: str) -> str:
        return _public_url_or_blank(value)


class RequiredLink(_Group):
    url: str = Field(max_length=500)
    anchor: str = Field(default="", max_length=120)

    @field_validator("url")
    @classmethod
    def _public(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("A link needs an address.")
        return _public_url_or_blank(value)


class LinkingSettings(_Group):
    internal_links: bool = True
    required_links: list[RequiredLink] = Field(default_factory=list, max_length=MAX_REQUIRED_LINKS)
    external_links: bool = True


class ImageSettings(_Group):
    featured_image: bool = True
    in_article: int = Field(default=2, ge=0, le=MAX_IN_ARTICLE_IMAGES)
    style: str = Field(default="photographic", max_length=80)


class TranslateSettings(_Group):
    languages: list[str] = Field(default_factory=list, max_length=MAX_TRANSLATIONS)

    @field_validator("languages")
    @classmethod
    def _known(cls, value: list[str]) -> list[str]:
        unknown = [code for code in value if code not in LANGUAGES]
        if unknown:
            raise ValueError(f"Unsupported language: {', '.join(unknown)}.")
        return list(dict.fromkeys(value))


class VideoSettings(_Group):
    youtube: bool = False


class ArticleSettings(_Group):
    content: ContentSettings = Field(default_factory=ContentSettings)
    knowledge: KnowledgeSettings = Field(default_factory=KnowledgeSettings)
    formatting: FormattingSettings = Field(default_factory=FormattingSettings)
    structure: StructureSettings = Field(default_factory=StructureSettings)
    linking: LinkingSettings = Field(default_factory=LinkingSettings)
    images: ImageSettings = Field(default_factory=ImageSettings)
    translate: TranslateSettings = Field(default_factory=TranslateSettings)
    videos: VideoSettings = Field(default_factory=VideoSettings)


class SettingsError(ValueError):
    """The settings can't be used; the message is safe to show."""


def _public_url_or_blank(value: str) -> str:
    value = value.strip()
    if not value:
        return ""
    try:
        return validate_public_url(value)
    except SSRFValidationError as exc:
        raise ValueError(f"{value} is not a public web address.") from exc


def parse_settings(raw: object) -> ArticleSettings:
    """Validated settings from a request body or a stored template; {} or None means defaults."""
    if raw in (None, ""):
        return ArticleSettings()
    if not isinstance(raw, dict):
        raise SettingsError("Settings must be an object.")
    try:
        return ArticleSettings.model_validate(raw)
    except ValidationError as exc:
        first = exc.errors()[0]
        where = ".".join(str(p) for p in first.get("loc", ()))
        message = str(first.get("msg", "Invalid value.")).removeprefix("Value error, ")
        raise SettingsError(f"{where}: {message}" if where else message) from exc


def merge(base: dict, overrides: dict) -> dict:
    """``overrides`` on top of ``base``, one level per group (a template plus one article's changes)."""
    merged = {k: dict(v) if isinstance(v, dict) else v for k, v in (base or {}).items()}
    for group, values in (overrides or {}).items():
        if isinstance(values, dict) and isinstance(merged.get(group), dict):
            merged[group].update(values)
        else:
            merged[group] = values
    return merged
