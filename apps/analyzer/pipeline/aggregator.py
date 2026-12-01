"""Industry detection for the recommendation engine. (The GEO score weights that
used to live here are retired; brand numbers are the Overview KPIs.)"""


def detect_industry(soup, text: str = "") -> str:
    """Detect the industry from page content using heuristics."""
    signals = []

    # Check meta keywords
    meta_kw = soup.find("meta", attrs={"name": "keywords"})
    if meta_kw and meta_kw.get("content"):
        signals.append(meta_kw["content"].lower())

    # Check meta description
    meta_desc = soup.find("meta", attrs={"name": "description"})
    if meta_desc and meta_desc.get("content"):
        signals.append(meta_desc["content"].lower())

    # Check title
    title = soup.find("title")
    if title and title.string:
        signals.append(title.string.lower())

    # Check body text
    signals.append(text[:1000].lower())

    combined = " ".join(signals)

    # Industry detection — score all industries, return best match
    # Use minimum_matches threshold: specific industries need fewer hits to win
    rules = [
        # (industry, keywords, min_matches, weight)
        # Specific/distinctive keywords carry more weight
        (
            "health",
            [
                "health",
                "medical",
                "doctor",
                "patient",
                "clinic",
                "hospital",
                "wellness",
                "therapy",
                "pharmaceutical",
            ],
            2,
            1.5,
        ),
        (
            "medical",
            ["diagnosis", "treatment", "symptom", "medication", "surgery", "prescription", "physician"],
            2,
            1.5,
        ),
        (
            "finance",
            [
                "finance",
                "banking",
                "investment",
                "loan",
                "mortgage",
                "insurance",
                "trading",
                "fintech",
                "crypto",
                "portfolio",
            ],
            2,
            1.3,
        ),
        (
            "legal",
            ["lawyer", "attorney", "legal", "law firm", "litigation", "court", "jurisdiction", "compliance"],
            2,
            1.3,
        ),
        (
            "ecommerce",
            [
                "shop",
                "store",
                "add to cart",
                "checkout",
                "shipping",
                "ecommerce",
                "e-commerce",
                "marketplace",
                "buy now",
            ],
            2,
            1.2,
        ),
        (
            "saas",
            [
                "saas",
                "subscription",
                "free trial",
                "pricing plan",
                "per month",
                "sign up for free",
                "dashboard",
                "integrations",
            ],
            2,
            1.0,
        ),
        (
            "education",
            [
                "course",
                "curriculum",
                "enrollment",
                "certificate",
                "university",
                "school",
                "learning management",
                "quiz",
                "lecture",
            ],
            2,
            1.2,
        ),
        ("news", ["journalist", "breaking news", "editorial", "newsroom", "wire service", "byline"], 2, 1.5),
        (
            "local_business",
            ["near me", "visit us", "store hours", "book appointment", "our location", "local delivery"],
            2,
            1.2,
        ),
    ]

    scores = {}
    for industry, keywords, min_matches, weight in rules:
        match_count = sum(1 for kw in keywords if kw in combined)
        if match_count >= min_matches:
            scores[industry] = match_count * weight

    if scores:
        return max(scores, key=scores.get)

    return "default"
