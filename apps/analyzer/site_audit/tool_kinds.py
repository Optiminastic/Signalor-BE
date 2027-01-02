"""Which catalogue kind a GEO Optimizer, Lighthouse, SiteOne or LibreCrawl finding is. Pure data.

Lighthouse names its audits with stable ids, so those match exactly. The other tools
only give text, so they match by pattern on the finding's wording (case-insensitive,
first match wins). NOISE lists findings that only report a fact ("32 external URLs
found") and are not something to fix; they never become actions.
"""

from __future__ import annotations

import re

TOOL_ENGINES = frozenset({"geo", "lighthouse", "siteone", "librecrawl"})

_SPEED_METRICS = (
    "largest-contentful-paint",
    "first-contentful-paint",
    "speed-index",
    "interactive",
    "total-blocking-time",
    "max-potential-fid",
    "cumulative-layout-shift",
    "server-response-time",
)
_HEAVY_CODE = (
    "bootup-time",
    "mainthread-work-breakdown",
    "unused-javascript",
    "unused-css-rules",
    "legacy-javascript",
    "legacy-javascript-insight",
    "render-blocking-insight",
    "render-blocking-resources",
    "forced-reflow-insight",
    "network-dependency-tree-insight",
    "lcp-discovery-insight",
    "third-party-summary",
    "dom-size",
    "dom-size-insight",
    "duplicated-javascript",
    "duplicated-javascript-insight",
)
_IMAGES = (
    "image-delivery-insight",
    "uses-optimized-images",
    "modern-image-formats",
    "offscreen-images",
    "uses-responsive-images",
)
_A11Y_NAMES = ("label-content-name-mismatch", "button-name", "link-name", "aria-required-children")

LIGHTHOUSE_KIND: dict[str, str] = {
    **dict.fromkeys(_SPEED_METRICS, "slow_page_load"),
    **dict.fromkeys(_HEAVY_CODE, "heavy_scripts"),
    **dict.fromkeys(_IMAGES, "images_not_optimised"),
    **dict.fromkeys(_A11Y_NAMES, "accessibility_labels"),
    "total-byte-weight": "heavy_page",
    "cache-insight": "caching_short",
    "uses-long-cache-ttl": "caching_short",
    "uses-text-compression": "compression_missing",
    "color-contrast": "low_contrast",
    "image-alt": "images_missing_alt",
    "svg-img-alt": "images_missing_alt",
    "target-size": "small_tap_targets",
    "label": "form_labels",
    "errors-in-console": "console_errors",
    "meta-description": "description_missing",
    "document-title": "title_missing",
    "html-has-lang": "language_not_set",
    "heading-order": "heading_order",
}


def _patterns(*pairs: tuple[str, str]) -> tuple[tuple[re.Pattern, str], ...]:
    return tuple((re.compile(p, re.IGNORECASE), kind) for p, kind in pairs)


GEO_KIND = _patterns(
    (r"blocks AI crawlers", "ai_bots_blocked"),
    (r"requires JavaScript to render", "needs_javascript"),
    (r"\[G-LINKS\]", "links_not_crawlable"),
    (r"\[G-SNIPPET\]", "text_hidden_from_previews"),
    (r"\[G-SITEMAP\]", "sitemap_missing"),
    (r"\[G-CANONICAL\] No rel=canonical", "canonical_missing"),
    (r"RSS/Atom feed", "news_feed_missing"),
    (r"robots\.txt could not be read", "robots_unreadable"),
    (r"robots\.txt.*(AI bots|Allow rules)", "ai_bots_not_allowed"),
    (r"Crawl-delay", "crawl_delay"),
    (r"llms\.txt", "llms_txt"),
    (r"<title> tag", "title_missing"),
    (r"rel=\"canonical\"", "canonical_missing"),
    (r"Open Graph", "og_missing"),
    (r"meta description", "description_missing"),
    (r"consistent brand name", "brand_name_inconsistent"),
    (r"sameAs links", "profiles_not_linked"),
    (r"/about\b", "about_page_link"),
    (r"contactPoint", "contact_details_markup"),
    (r"JSON-LD script.*parse errors", "jsonld_invalid"),
    (r"Add WebSite (JSON-LD )?schema", "website_markup_missing"),
    (r"Add Organization (JSON-LD )?schema", "organization_markup_missing"),
    (r"FAQPage", "faq_markup"),
    (r"^Incomplete \w+ schema", "structured_data_incomplete"),
    (r"Product schema", "product_markup_incomplete"),
    (r"potentialAction|SearchAction", "site_search_markup"),
    (r"single H1", "h1_missing"),
    (r"Expand content to|Content is thin", "thin_content"),
    (r"H2/H3 subheadings", "subheadings_missing"),
    (r"Front-load", "key_info_first"),
    (r"promotional CTAs", "too_promotional"),
    (r"Keyword stuffing", "keyword_overuse"),
    (r"boilerplate", "main_content_unclear"),
    (r"lang attribute", "language_not_set"),
    (r"numerical data", "add_facts_numbers"),
    (r"authoritative sources", "cite_sources"),
    (r"\.well-known/ai\.txt|/ai/(summary|faq|service)\.json", "ai_info_files"),
    (r"labels to forms", "form_labels"),
    (r"lack descriptive alt text", "images_missing_alt"),
    (r"VideoObject", "video_markup"),
    (r"Video without captions", "video_captions"),
    (r"Audio content without", "audio_transcript"),
    (r"X-Robots-Tag", "noindex"),
    (r"noai directive", "noai_set"),
    (r"prompt instructions|Prompt injection|Hidden text|Injection pattern", "hidden_instructions"),
    (r"\[G-BYLINE\]", "author_missing"),
    (r"\[G-DATES\]", "dates_missing"),
    (r"redirects \d+ times before the page loads", "redirect_chain"),
)

SITEONE_KIND = _patterns(
    (r"Brotli", "compression_missing"),
    (r"without image alt", "images_missing_alt"),
    (r"description .*duplicity", "description_duplicate"),
    (r"more than \d+ requests|transfer-size budget|large inline SVGs", "heavy_page"),
    (r"HTML structural issues", "html_errors"),
    (r"without <h1>", "h1_missing"),
    (r"multiple <h1>", "h1_multiple"),
    (r"skipped heading levels", "heading_order"),
    (r"unnamed links/buttons", "accessibility_labels"),
    (r"meta description outside", "description_length"),
    (r"without a meta description", "description_missing"),
    (r"title outside", "title_length"),
    (r"not cacheable", "caching_short"),
    (r"^Security\b", "security_headers"),
)

LIBRECRAWL_TEXT_KIND = _patterns((r"^Duplicate Title$", "title_duplicate"))

NOISE: dict[str, tuple[re.Pattern, ...]] = {
    "siteone": tuple(
        re.compile(p, re.IGNORECASE)
        for p in (
            r"^Loaded robots\.txt",
            r"^External URLs\b",
            r"^Redirects\b",
            r"^Skipped URLs\b",
            r"^HTTP headers\b",
            r"^DNS IPv6",
        )
    ),
    "geo": tuple(
        re.compile(p, re.IGNORECASE)
        for p in (
            r"WebMCP",  # an experimental Chrome feature, not a fix
            r"^This page exposes user-generated content",  # advisory only; real injections stay
        )
    ),
}

_TEXT_KIND = {"geo": GEO_KIND, "siteone": SITEONE_KIND, "librecrawl": LIBRECRAWL_TEXT_KIND}


def kind_for(engine: str, key: str, title: str) -> str | None:
    """The catalogue kind for one tool finding, or None when it has none."""
    if engine == "lighthouse":
        return LIGHTHOUSE_KIND.get(key)
    for pattern, kind in _TEXT_KIND.get(engine, ()):
        if pattern.search(title):
            return kind
    return None


def is_noise(engine: str, title: str) -> bool:
    """True for findings that only report a fact and are nothing to fix."""
    return any(p.search(title) for p in NOISE.get(engine, ()))
