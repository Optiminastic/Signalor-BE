"""Read a page's content as sections, the way a reader sees it.

Only the text that a visitor reads is kept: scripts, styles, navigation, header,
footer and forms are dropped, so the Page Enhancer never shows CSS or JavaScript.
The page is split at its headings (h2, else h3) and each section gets a format
(prose, list, cards, key-value grid, table, FAQ) from fixed rules, never an AI
guess. The format becomes the section's guardrail, so a rewrite keeps its shape.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from bs4 import BeautifulSoup, Tag

TEXT_TAGS = ("h1", "h2", "h3", "h4", "p", "li", "dt", "dd", "th", "td", "summary")
HEADING_TAGS = ("h1", "h2", "h3", "h4")
DROP_TAGS = ("script", "style", "noscript", "template", "svg", "iframe")
SKIP_PARENTS = ("nav", "header", "footer", "form", "aside")
MIN_BLOCK_CHARS = 3
MAX_BLOCK_CHARS = 600
MAX_SECTIONS = 10
MAX_BLOCKS_PER_SECTION = 12
MIN_LIST_ITEMS = 3
MIN_CARDS = 3
MIN_FAQ_QUESTIONS = 2
MIN_GRID_CELLS = 4
LIST_SHARE = 0.6
CARD_BLURB_CHARS = 320

PROSE = "prose"
LIST = "list"
CARDS = "cards"
GRID = "grid"
TABLE = "table"
FAQ = "faq"

GUARDRAILS = {
    PROSE: "Keep it prose with the same number of paragraphs and the page's own tone.",
    LIST: "Keep it a list with the same items. One short line per item; never write paragraphs.",
    CARDS: "Keep the cards. Tighten each card's heading and blurb; never merge them into prose.",
    GRID: "Keep the label and value layout. Refine the values only; never turn it into prose.",
    TABLE: "Keep the table's rows and columns. Refine cell text only.",
    FAQ: "Keep the question and answer pairs. Answer each question in its first sentence.",
}


@dataclass
class Section:
    index: int
    heading: str
    blocks: list[dict] = field(default_factory=list)
    format: str = PROSE
    format_label: str = ""

    @property
    def code(self) -> str:
        return f"S{self.index + 1}"

    @property
    def guardrail(self) -> str:
        return GUARDRAILS[self.format]

    @property
    def text(self) -> str:
        return " ".join(b["text"] for b in self.blocks)


def _clean_root(html: str | bytes) -> tuple[str, Tag]:
    soup = BeautifulSoup(html or "", "lxml")
    for junk in soup(DROP_TAGS):
        junk.decompose()
    title = (soup.title.get_text(" ", strip=True) if soup.title else "")[:200]
    return title, soup.find("main") or soup.body or soup


def _blocks(root: Tag) -> list[dict]:
    """Visible text blocks in page order, deduped, each tagged with its element."""
    out: list[dict] = []
    seen: set[str] = set()
    for el in root.find_all(TEXT_TAGS):
        if el.find_parent(SKIP_PARENTS) or el.find(TEXT_TAGS):
            continue
        text = " ".join(el.get_text(" ", strip=True).split())
        if len(text) < MIN_BLOCK_CHARS or len(text) > MAX_BLOCK_CHARS or text.lower() in seen:
            continue
        seen.add(text.lower())
        out.append({"index": len(out), "tag": el.name, "text": text})
    return out


def _split_level(blocks: list[dict]) -> str:
    return "h2" if any(b["tag"] == "h2" for b in blocks) else "h3"


def _group(blocks: list[dict]) -> list[Section]:
    level = _split_level(blocks)
    sections: list[Section] = []
    current = Section(index=0, heading="")
    for block in blocks:
        starts = block["tag"] == level or (block["tag"] == "h1" and not current.blocks)
        if starts and (current.blocks or current.heading):
            sections.append(current)
            current = Section(index=len(sections), heading="")
        if starts and not current.heading:
            current.heading = block["text"]
            continue
        current.blocks.append(block)
    if current.blocks or current.heading:
        sections.append(current)
    return [s for s in sections if s.blocks]


def _count(section: Section, tags: tuple[str, ...]) -> int:
    return sum(1 for b in section.blocks if b["tag"] in tags)


def detect_format(section: Section) -> tuple[str, str]:
    """(format key, label) for a section, from its blocks alone."""
    questions = sum(1 for b in section.blocks if b["text"].rstrip().endswith("?"))
    if questions >= MIN_FAQ_QUESTIONS or _count(section, ("summary",)) >= MIN_FAQ_QUESTIONS:
        return FAQ, f"FAQ ({max(questions, _count(section, ('summary',)))} questions)"
    if _count(section, ("dt", "dd")) >= MIN_GRID_CELLS:
        return GRID, "Key-value grid"
    if _count(section, ("td", "th")) >= MIN_GRID_CELLS:
        return TABLE, "Table"
    items = _count(section, ("li",))
    if items >= MIN_LIST_ITEMS and items >= LIST_SHARE * len(section.blocks):
        return LIST, f"Bullet list ({items} items)"
    cards = _count(section, ("h3", "h4"))
    texts = [b for b in section.blocks if b["tag"] not in HEADING_TAGS]
    if cards >= MIN_CARDS and all(len(b["text"]) <= CARD_BLURB_CHARS for b in texts):
        return CARDS, f"Cards ({cards})"
    paragraphs = max(_count(section, ("p",)), 1)
    return PROSE, f"Prose ({paragraphs} paragraph{'s' if paragraphs != 1 else ''})"


def parse_sections(html: str | bytes) -> tuple[str, list[Section]]:
    """(page title, up to MAX_SECTIONS sections of readable content)."""
    title, root = _clean_root(html)
    sections = _group(_blocks(root))[:MAX_SECTIONS]
    for i, section in enumerate(sections):
        section.index = i
        section.blocks = section.blocks[:MAX_BLOCKS_PER_SECTION]
        if not section.heading:
            section.heading = "Introduction" if i == 0 else f"Section {i + 1}"
        section.format, section.format_label = detect_format(section)
    return title, sections
