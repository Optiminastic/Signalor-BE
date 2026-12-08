"""
Natural-writing filter for suggested replies: removes the habits that make a reply read
as machine-written. Pure functions, no network.

Two kinds of rule:

- **Fixes**: safe, mechanical rewrites applied to every draft (long dashes, "Additionally,",
  "I hope this helps", "utilize"...). They never change meaning.
- **Tells**: words and phrases that can't be fixed safely by code ("delve", "game-changer",
  "Here's why"). They are counted; the writer asks the model for one rewrite when a
  draft has too many, and the owner sees the rest highlighted.

The lists are our own, informed by public catalogues of AI writing habits (Wikipedia's
"Signs of AI writing" field guide and the Antislop over-represented phrase lists).
They are deliberately conservative: a word only goes in when people use it far less
than models do, so honest replies aren't flagged.
"""

from __future__ import annotations

import re

# A rewrite is requested when a draft has at least this many tells.
REWRITE_AT = 2

# (pattern, replacement). Applied in order, case-insensitive.
_FIXES: list[tuple[str, str]] = [
    (r"\s*[—–]\s*", ", "),  # em/en dash -> comma
    (r"[“”]", '"'),
    (r"[‘’]", "'"),
    (r"(?m)^\s*(great|good|excellent) question[.!]?\s*", ""),
    (r"(?m)^\s*(in conclusion|in summary|to sum up|overall|ultimately),\s*", ""),
    (r"\b(additionally|furthermore|moreover),\s*", "also, "),
    (r"(^|(?<=[.!?\n])\s?)here'?s (why|the thing|the deal|what you need to know):\s*", r"\g<1>"),
    (r"\bit'?s (important|worth) (to note|noting) that\s+", ""),
    (r"\bit is (important|worth) (to note|noting) that\s+", ""),
    # Sign-offs, on their own line or ending the last sentence of a line.
    (r"(?m)(^|(?<=[.!?]))[ \t]*(i )?hope (this|that) helps[.!]*[ \t]*$", ""),
    (r"(?m)(^|(?<=[.!?]))[ \t]*(good luck|happy printing|cheers)[.!]*[ \t]*$", ""),
    (r"\butili[sz]e\b", "use"),
    (r"\butili[sz]ing\b", "using"),
    (r"\bin order to\b", "to"),
]

# Tells: words/phrases models overuse. Matched on word boundaries, case-insensitive.
TELLS: tuple[str, ...] = (
    "delve",
    "tapestry",
    "testament to",
    "navigate the",
    "in today's",
    "landscape",
    "game-changer",
    "game changer",
    "elevate",
    "seamless",
    "seamlessly",
    "leverage",
    "crucial",
    "pivotal",
    "foster",
    "embark",
    "realm",
    "unlock",
    "empower",
    "when it comes to",
    "whether you're",
    "a wide range of",
    "look no further",
    "here's why",
    "here's the thing",
    "let's dive",
    "dive into",
    "comprehensive",
    "meticulous",
    "boasts",
    "vibrant",
    "top-notch",
    "plays a key role",
    "plays a crucial role",
    "key takeaway",
    "rest assured",
    "at the end of the day",
    "it's essential",
    "ensure that",
    # Generic overviews: an answer to "anyone" instead of to the person who asked.
    "several factors",
    "various factors",
    "a few factors",
    "your specific needs",
    "depending on your needs",
    "there are many options",
    "there are several options",
    "consider the following",
    "a few things to consider",
    "the best option for you",
)
_TELL_RE = re.compile(r"(?<![a-z])(" + "|".join(re.escape(t) for t in TELLS) + r")(?![a-z])", re.I)
_BOLD_RE = re.compile(r"\*\*[^*\n]+\*\*")


def fix(text: str) -> str:
    """Apply the safe fixes. Pure."""
    out = text or ""
    for pattern, replacement in _FIXES:
        out = re.sub(pattern, replacement, out, flags=re.I)
    out = re.sub(r",\s*,", ",", out)
    out = re.sub(r"[ \t]{2,}", " ", out)
    out = re.sub(r"\n{3,}", "\n\n", out)
    return _capitalise_sentences(out).strip()


def _capitalise_sentences(text: str) -> str:
    """Upper-case a sentence start a fix left lower-case ("Overall, the ink" -> "The ink").

    Only a plain word followed by a space, comma or apostrophe is touched, so a line that
    starts with a domain or a link ("scrnstudio.in has...") stays as written.
    """
    return re.sub(
        r"(^|\n|[.!?] )([a-z])(?=[a-z]*[ ,'])",
        lambda m: m.group(1) + m.group(2).upper(),
        text,
    )


def tells(text: str) -> list[str]:
    """Distinct tells left in ``text``, in order of appearance (lower-case). Pure."""
    found: list[str] = []
    for match in _TELL_RE.finditer(text or ""):
        word = match.group(1).lower()
        if word not in found:
            found.append(word)
    if _BOLD_RE.search(text or "") and "bold headings" not in found:
        found.append("bold headings")
    return found


def needs_rewrite(text: str) -> bool:
    return len(tells(text)) >= REWRITE_AT
