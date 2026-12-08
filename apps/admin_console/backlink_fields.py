"""Option lists for a vendor's domain, shared by the forms, the import and the tables.

Stored in ``BacklinkProduct.extras`` (``link_rel``, ``domain_type``, ``spam_score``),
so the customer-facing columns and their filters stay as they are. ``do_follow``
is kept in step with the link type.
"""

# "Link type" as the admin sees it: the link's rel attribute.
LINK_RELS = {
    "follow": "Follow",
    "nofollow": "NoFollow",
    "sponsored": "Sponsored",
    "ugc": "UGC",
}

DOMAIN_TYPES = {
    "news_media": "News & Media",
    "niche_blog": "Niche Blogs",
    "business_corporate": "Business & Corporate",
    "educational": "Educational (.edu)",
    "government": "Government (.gov)",
    "research_statistics": "Research & Statistics",
    "industry_publication": "Industry Publications",
    "business_directory": "Business Directories",
    "review_ratings": "Review & Ratings",
    "forum_community": "Forums & Communities",
    "saas_technology": "SaaS & Technology",
    "local_regional": "Local & Regional",
    "nonprofit_association": "Nonprofit & Associations",
    "ecommerce_retail": "E-commerce & Retail",
}

# New domains are priced and paid in these.
DOMAIN_CURRENCIES = ("USD", "INR")


def rel_of(product) -> str:
    """A product's link type, falling back to do_follow for rows that predate it."""
    rel = (product.extras or {}).get("link_rel")
    return rel if rel in LINK_RELS else ("follow" if product.do_follow else "nofollow")
