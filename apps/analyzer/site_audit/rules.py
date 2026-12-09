"""What signalor.ai tells a customer about each kind of Site Audit issue. Pure data.

The engines (CodoSEO, LibreCrawl, ...) name the same problem in different words and
rate it with their own severity. This catalogue is the one place that decides, per kind
of issue: the customer-facing name, pillar, priority, effort, whether the code agent
can fix it, why it matters, and the steps to fix it. Engines map their issues onto these
kinds in mapping.py; an issue with no kind here keeps the engine's wording.

Finding codes for these kinds are `sa:<kind>`, so two engines reporting the same issue
become one action.
"""

from __future__ import annotations

from dataclasses import dataclass

# Google's server response (TTFB) bands: good < 800 ms, poor > 1800 ms.
RESPONSE_GOOD_MS = 800
RESPONSE_POOR_MS = 1800

XP_BY_PRIORITY = {"high": 60, "medium": 40, "low": 20}
EASY_MAX_MINUTES = 20  # up to this much work counts as "easy"


@dataclass(frozen=True)
class Rule:
    label: str
    pillar: str
    priority: str  # high | medium | low
    minutes: int  # realistic effort for the whole fix
    code_fixable: bool  # can an in-repo code change fix it (the GitHub agent)?
    why: str
    steps: tuple[str, ...]

    @property
    def difficulty(self) -> str:
        return "easy" if self.minutes <= EASY_MAX_MINUTES else "medium"

    @property
    def xp(self) -> int:
        return XP_BY_PRIORITY[self.priority]

    def guide(self) -> str:
        """The fix steps as the numbered markdown list the action page renders."""
        return "\n".join(f"{n}. {step}" for n, step in enumerate(self.steps, start=1))


def _rule(label, pillar, priority, minutes, code_fixable, why, *steps) -> Rule:
    return Rule(label, pillar, priority, minutes, code_fixable, why, tuple(steps))


RULES: dict[str, Rule] = {
    # ── Pages that fail ────────────────────────────────────────────────────
    "http4xx": _rule(
        "Pages return a 4xx error",
        "technical",
        "high",
        30,
        False,
        "Search engines and AI crawlers drop pages that answer with an error, and every link to them is wasted.",
        "Open each affected URL and confirm it really returns an error.",
        "If the page moved, add a 301 redirect to its new address.",
        "If it is gone for good, remove the links that point to it (menus, sitemap, internal links).",
    ),
    "http5xx": _rule(
        "Pages return a server error (5xx)",
        "technical",
        "high",
        60,
        False,
        "A server error tells crawlers the site is unreliable; repeated errors get pages dropped from the index.",
        "Check your server or hosting logs for the affected URLs at the time of the crawl.",
        "Fix the failing code path or resource limit behind the error.",
        "Re-run the analysis to confirm the pages answer with 200.",
    ),
    "redirect_chain": _rule(
        "Redirect chains (2 or more hops)",
        "technical",
        "medium",
        30,
        True,
        "Each extra hop slows crawlers down and some AI crawlers stop following after one or two.",
        "For each affected URL, find the final destination of the chain.",
        "Point the first redirect straight at that final URL.",
        "Update internal links to use the final URL directly.",
    ),
    "redirect_loop": _rule(
        "Redirect loops",
        "technical",
        "high",
        30,
        False,
        "A loop never reaches a page, so the URL cannot be crawled or cited at all.",
        "Trace the redirects of each affected URL until the loop repeats.",
        "Remove or correct the rule that sends the request back to an earlier URL.",
    ),
    # ── Indexing ───────────────────────────────────────────────────────────
    "robots_blocks_site": _rule(
        "robots.txt blocks the whole site",
        "technical",
        "high",
        10,
        True,
        "Crawlers that obey robots.txt cannot read any page, so nothing can rank or be cited.",
        "Open /robots.txt and find the `Disallow: /` rule.",
        "Remove it, or limit it to the paths that really must stay private.",
    ),
    "noindex": _rule(
        "Pages are set to noindex",
        "technical",
        "medium",
        15,
        True,
        "A noindex page is left out of search results and AI answers on purpose; make sure that is intended.",
        "Review each affected page: should it appear in search?",
        "If yes, remove `noindex` from its robots meta tag or X-Robots-Tag header.",
    ),
    "canonical_missing": _rule(
        "Canonical URL is missing",
        "technical",
        "low",
        15,
        True,
        "Without a canonical, engines guess which version of a page to index and can split its signals.",
        'Add `<link rel="canonical" href="...">` to the <head> of each affected page.',
        "Use the page's own preferred, absolute URL.",
    ),
    "blocked_by_robots": _rule(
        "Pages are blocked by robots.txt",
        "technical",
        "medium",
        15,
        True,
        "Crawlers that obey robots.txt skip these pages, so they cannot rank or be cited.",
        "Check whether each affected page should be public.",
        "If yes, remove or narrow the `Disallow` rule in /robots.txt that matches it.",
    ),
    "fetch_failed": _rule(
        "Pages could not be fetched",
        "technical",
        "medium",
        30,
        False,
        "If our crawler could not load these pages, some search and AI crawlers may fail the same way.",
        "Open each affected URL in a browser; if it loads, your server or firewall refused automated requests.",
        "Check server logs and firewall or CDN bot rules for those requests.",
    ),
    "sitemap_noindex": _rule(
        "Sitemap lists pages set to noindex",
        "technical",
        "medium",
        15,
        True,
        "The sitemap asks engines to index pages that tell them not to, which sends mixed signals.",
        "Remove the listed pages from the sitemap, or remove their noindex if they should be indexed.",
    ),
    "deep_page": _rule(
        "Pages are more than 3 clicks from the homepage",
        "technical",
        "low",
        30,
        True,
        "Deeply buried pages are crawled less often and look less important.",
        "Link to each affected page from a menu, hub page or related page nearer the homepage.",
    ),
    "nofollow_internal_links": _rule(
        "Pages have nofollow internal links",
        "technical",
        "low",
        15,
        True,
        "Nofollow on your own links tells crawlers not to follow them to your other pages.",
        'Remove `rel="nofollow"` from internal links on the affected pages.',
    ),
    "canonical_to_non200": _rule(
        "Canonical points to a broken URL",
        "technical",
        "medium",
        15,
        True,
        "Engines are told to index a URL that does not load, so the page itself may be dropped.",
        "Update each canonical to a URL that returns 200, usually the page's own URL.",
    ),
    # ── On-page ────────────────────────────────────────────────────────────
    "title_missing": _rule(
        "Pages have no title",
        "content",
        "high",
        15,
        True,
        "The title is the first thing search and AI engines read to understand and label a page.",
        "Add a unique `<title>` of 30 to 60 characters to each affected page.",
        "Lead with what the page is about, then the brand.",
    ),
    "title_too_long": _rule(
        "Titles are over 60 characters",
        "content",
        "low",
        15,
        True,
        "Long titles get cut off in results, so the part that names the page may not show.",
        "Shorten each affected title to 60 characters or fewer.",
        "Keep the main topic at the start.",
    ),
    "title_too_short": _rule(
        "Titles are under 30 characters",
        "content",
        "low",
        15,
        True,
        "A very short title gives engines too little to tell what the page offers.",
        "Expand each affected title to 30 to 60 characters with the page's main topic.",
    ),
    "title_duplicate": _rule(
        "Titles are used on more than one page",
        "content",
        "medium",
        20,
        True,
        "Duplicate titles make pages compete with each other and blur what each one is for.",
        "Give every affected page its own title that names what is unique about it.",
    ),
    "description_missing": _rule(
        "Meta descriptions are missing",
        "content",
        "medium",
        15,
        True,
        "Engines then write their own summary, often from the wrong part of the page.",
        'Add `<meta name="description" content="...">` of 120 to 160 characters to each affected page.',
        "Summarise what the visitor gets on that page.",
    ),
    "description_too_long": _rule(
        "Meta descriptions are over 160 characters",
        "content",
        "low",
        10,
        True,
        "Long descriptions are cut off in results.",
        "Shorten each affected description to 160 characters or fewer.",
    ),
    "description_too_short": _rule(
        "Meta descriptions are too short",
        "content",
        "low",
        10,
        True,
        "A short description wastes the space engines show under the title.",
        "Expand each affected description to 120 to 160 characters.",
    ),
    "description_duplicate": _rule(
        "Meta descriptions are used on more than one page",
        "content",
        "low",
        20,
        True,
        "Identical descriptions make different pages look the same to engines.",
        "Write a description for each affected page that matches its own content.",
    ),
    "h1_missing": _rule(
        "Pages have no H1 heading",
        "content",
        "medium",
        15,
        True,
        "The H1 tells search and AI engines what the page is about; without it they rely on weaker signals.",
        "Add one `<h1>` near the top of each affected page that names its main topic.",
        "Check it is in the page HTML itself, not only added later by JavaScript.",
    ),
    "h1_multiple": _rule(
        "Pages have more than one H1",
        "content",
        "low",
        15,
        True,
        "Several H1s blur which topic the page is about; empty H1s add noise for engines.",
        "Keep one `<h1>` per page for its main topic.",
        "Change the other H1s to `<h2>` or `<h3>`, and remove empty ones.",
    ),
    "h1_duplicate": _rule(
        "H1 headings are used on more than one page",
        "content",
        "low",
        20,
        True,
        "Pages with the same H1 look interchangeable to engines.",
        "Rewrite each affected H1 so it names what is unique about that page.",
    ),
    "thin_content": _rule(
        "Pages have very little text",
        "content",
        "medium",
        60,
        False,
        "Engines rarely cite a page that has too little text to answer a question.",
        "Add useful, specific text to each affected page: what it is, who it is for, key facts.",
        "Answer the questions a buyer would ask about it.",
    ),
    "content_duplicate": _rule(
        "Pages duplicate other pages",
        "content",
        "medium",
        30,
        True,
        "Duplicate pages split signals and engines pick one version, not always yours.",
        "Merge the duplicates into one page, or point the copies at it with a canonical tag.",
    ),
    "images_missing_alt": _rule(
        "Images are missing alt text",
        "content",
        "low",
        20,
        True,
        "AI and search engines cannot see images; alt text is how they learn what an image shows.",
        "Add a short `alt` description to each meaningful image on the affected pages.",
        'Use `alt=""` only for purely decorative images.',
    ),
    # ── Links ──────────────────────────────────────────────────────────────
    "links_to_broken": _rule(
        "Pages link to broken URLs",
        "technical",
        "medium",
        20,
        True,
        "Broken links waste crawl time and make the site look unmaintained.",
        "Open each affected page and find the links listed below.",
        "Point them at a working URL, or remove them.",
    ),
    "external_links_broken": _rule(
        "Pages link to broken external sites",
        "technical",
        "low",
        20,
        True,
        "Links to dead pages make your content look out of date to readers and engines.",
        "Update each broken external link to a working source, or remove it.",
    ),
    "links_to_redirect": _rule(
        "Internal links point to redirects",
        "technical",
        "low",
        20,
        True,
        "Each redirect adds a hop for crawlers; linking to the final URL is faster.",
        "Replace each listed link with the URL it finally redirects to.",
    ),
    "orphan": _rule(
        "Pages with no internal links to them",
        "technical",
        "medium",
        20,
        True,
        "Crawlers find pages through links; an orphan page is easy to miss and looks unimportant.",
        "Link to each affected page from at least one related page or menu.",
    ),
    # ── Sitemap and technical ──────────────────────────────────────────────
    "not_in_sitemap": _rule(
        "Indexable pages are missing from the sitemap",
        "technical",
        "low",
        15,
        True,
        "The sitemap is how crawlers learn which pages matter; missing pages are found later or not at all.",
        "Add each affected URL to your XML sitemap.",
        "Make sure the sitemap is listed in robots.txt.",
    ),
    "sitemap_non200": _rule(
        "Sitemap lists pages that do not load",
        "technical",
        "medium",
        15,
        True,
        "Listing broken URLs in the sitemap wastes crawl budget and lowers trust in it.",
        "Remove the listed URLs from the sitemap, or fix them so they return 200.",
    ),
    "sitemap_missing": _rule(
        "The site has no XML sitemap",
        "technical",
        "medium",
        30,
        True,
        "Without a sitemap, crawlers rely on links alone to find your pages.",
        "Generate an XML sitemap of every indexable page (most CMSs have a setting or plugin).",
        "Reference it in robots.txt with a `Sitemap:` line.",
    ),
    "mixed_content": _rule(
        "HTTPS pages load HTTP resources",
        "technical",
        "medium",
        30,
        True,
        "Browsers block insecure resources, so parts of the page may not load for visitors or crawlers.",
        "Change the listed resource URLs from `http://` to `https://`.",
    ),
    "not_https": _rule(
        "Pages are served over HTTP",
        "technical",
        "high",
        60,
        False,
        "Insecure pages are marked as not secure and rank lower.",
        "Install a TLS certificate and redirect every HTTP URL to its HTTPS version.",
    ),
    "slow_response": _rule(
        "Slow server response time",
        "technical",
        "medium",
        120,
        False,
        "Slow servers make crawlers fetch fewer pages, and AI engines that fetch pages live time out and skip them.",
        "Measure the server response time (TTFB) of the listed pages.",
        "Cache pages at a CDN or the edge so the server is not hit on every request.",
        "Profile slow database queries and server-side code on those pages.",
        "Turn on compression (gzip or Brotli).",
    ),
    "heavy_page": _rule(
        "Pages are very large",
        "technical",
        "low",
        60,
        False,
        "Heavy pages load slowly and some crawlers stop reading before the end.",
        "Compress and resize the biggest images on each affected page.",
        "Remove unused scripts and styles.",
    ),
    "og_missing": _rule(
        "Open Graph tags are missing",
        "entity",
        "low",
        15,
        True,
        "Without Open Graph tags, shared links show no proper title or image.",
        "Add `og:title`, `og:description` and `og:image` meta tags to each affected page.",
    ),
    "no_structured_data": _rule(
        "Pages have no structured data",
        "schema",
        "medium",
        30,
        True,
        "Structured data (JSON-LD) gives engines machine-readable facts about the page.",
        "Add a JSON-LD block that fits each page type (Organization, Product, Article, FAQPage).",
        "Validate it with Google's Rich Results Test.",
    ),
    "jsonld_invalid": _rule(
        "Structured data does not parse",
        "schema",
        "medium",
        20,
        True,
        "Broken JSON-LD is ignored, so engines get none of its facts.",
        "Paste each affected page's JSON-LD into a validator and fix the syntax errors.",
    ),
    # ── Images ─────────────────────────────────────────────────────────────
    "broken_image": _rule(
        "Broken images",
        "technical",
        "medium",
        20,
        True,
        "A broken image leaves a hole on the page for visitors and gives engines nothing to read.",
        "Open each image URL listed below and confirm it fails to load.",
        "Re-upload the image or point the page at the right file, or remove it.",
    ),
    "bot_blocked": _rule(
        "Some files refuse automated requests",
        "technical",
        "low",
        30,
        False,
        "Your server or firewall refused our crawler for these files while browsers load them; "
        "some AI crawlers may be refused the same way.",
        "Check the listed URLs load normally in a browser (they usually do).",
        "If you want AI crawlers to read them, review your firewall or CDN bot rules for these paths.",
    ),
}


def response_priority(max_ms: float) -> str:
    """Poor (over 1.8 s) is a real problem; 'needs improvement' is worth doing but minor."""
    return "high" if max_ms > RESPONSE_POOR_MS else "low"
