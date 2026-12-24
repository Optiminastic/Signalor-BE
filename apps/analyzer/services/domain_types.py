"""Well-known sites and the type each one is (Domain analysis).

The most specific entry wins, so a part of a big site can have its own type:
play.google.com is an app store while google.com (whose cited links are Maps listings)
is a directory. Anything not listed here is labelled by the model."""

from __future__ import annotations

import re

from ..models import DomainCategory

C = DomainCategory.Category

_SITES: dict[str, str] = {
    C.REVIEWS: """
        g2.com capterra.com capterra.in trustpilot.com trustradius.com clutch.co tripadvisor.com
        tripadvisor.in yelp.com glassdoor.com glassdoor.co.in ambitionbox.com getapp.com
        softwareadvice.com sitejabber.com mouthshut.com goodfirms.co reviews.io consumerreports.org
    """,
    C.MARKETPLACES: """
        amazon.com amazon.in amazon.co.uk amazon.de amazon.ca amazon.com.au amazon.ae flipkart.com
        etsy.com ebay.com ebay.co.uk walmart.com alibaba.com aliexpress.com made-in-china.com meesho.com
        myntra.com apps.apple.com play.google.com apps.shopify.com store.steampowered.com itch.io
        appsource.microsoft.com chromewebstore.google.com fiverr.com upwork.com
    """,
    C.DIRECTORIES: """
        crunchbase.com alternativeto.net saashub.com kompass.com producthunt.com indiamart.com
        justdial.com tradeindia.com exportersindia.com sulekha.com yellowpages.com thomasnet.com
        google.com google.co.in google.co.uk bing.com duckduckgo.com yahoo.com
    """,
    C.NEWS: """
        nytimes.com theguardian.com bbc.co.uk bbc.com reuters.com bloomberg.com forbes.com cnbc.com
        techcrunch.com theverge.com wired.com businessinsider.com wsj.com ft.com cnn.com
        indiatimes.com thehindu.com ndtv.com venturebeat.com news.google.com
        finance.yahoo.com news.yahoo.com
    """,
    C.RESEARCH: """
        gartner.com forrester.com idc.com hfsresearch.com statista.com mckinsey.com pewresearch.org
        nielsen.com ipsos.com grandviewresearch.com mordorintelligence.com marketsandmarkets.com
        cbinsights.com
    """,
    C.SOCIAL: """
        linkedin.com x.com twitter.com facebook.com instagram.com threads.net threads.com bsky.app
        tiktok.com pinterest.com pinterest.co.uk snapchat.com
    """,
    C.FORUMS: """
        reddit.com quora.com stackoverflow.com stackexchange.com superuser.com serverfault.com
        askubuntu.com news.ycombinator.com discord.com discourse.org
    """,
    C.VIDEO: "youtube.com youtu.be vimeo.com twitch.tv dailymotion.com loom.com",
    C.BLOGS: """
        medium.com substack.com dev.to blogspot.com wordpress.com hashnode.dev tumblr.com ghost.io
    """,
    C.DOCS: """
        github.com gitlab.com bitbucket.org readthedocs.io npmjs.com pypi.org developer.mozilla.org
        python.org w3.org w3schools.com geeksforgeeks.org docs.aws.amazon.com developers.google.com
        cloud.google.com support.google.com learn.microsoft.com developer.apple.com shopify.dev
    """,
    C.INSTITUTIONAL: """
        wikipedia.org wikidata.org wikimedia.org britannica.com investopedia.com fandom.com
        who.int nature.com sciencedirect.com springer.com jstor.org arxiv.org researchgate.net
        scholar.google.com coursera.org edx.org khanacademy.org udemy.com
    """,
}
_TYPE_OF = {site: category for category, sites in _SITES.items() for site in sites.split()}

# .edu, .gov, .edu.in, .gov.uk, .ac.uk, .nic.in ... (.ac alone is an ordinary country domain).
_INSTITUTION = re.compile(r"\.(?:(?:edu|gov|mil)(?:\.[a-z]{2})?|(?:ac|nic)\.[a-z]{2})$")


def known_type(domain: str) -> str | None:
    """The type of a well-known site or one of its subdomains; None when it isn't listed."""
    labels = domain.split(".")
    for start in range(len(labels) - 1):
        if category := _TYPE_OF.get(".".join(labels[start:])):
            return category
    return C.INSTITUTIONAL if _INSTITUTION.search(domain) else None
