"""Turns a written article (blocks) into the page Markdown the Content page edits.

Layout, in order: TL;DR, Introduction, Key takeaways, Contents, the sections (with
optional tables, quotes and the video), Conclusion, the call to action, Further
reading (any required link the writer left out), then FAQs.

Links: the writer may only use addresses we hand it (the brand's own pages, the
links the person requires) plus outside sources that were checked as reachable.
Any other link is turned back into plain text, so a made-up address never ships.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from .content_page import CONTENTS, FAQ, INTRO, TLDR, PageDraft, anchor, faq_block, faq_items

LINK = re.compile(r"\[([^\]\n]{1,200})\]\((https?://[^)\s]{1,500})\)")
MAX_TABLE_ROWS = 12
MAX_TABLE_COLUMNS = 6
MIN_SECTIONS_FOR_CONTENTS = 3

# Section labels per language. English matches content_page, so the Content page's
# FAQ switch and Contents rebuild keep working on English articles.
LABELS = {
    "en": {
        "intro": INTRO,
        "takeaways": "Key takeaways",
        "contents": CONTENTS,
        "conclusion": "Conclusion",
        "further": "Further reading",
        "faq": FAQ,
        "video": "Watch",
    },
    "es": {
        "intro": "Introducción",
        "takeaways": "Puntos clave",
        "contents": "Contenido",
        "conclusion": "Conclusión",
        "further": "Lecturas recomendadas",
        "faq": "Preguntas frecuentes",
        "video": "Ver",
    },
    "fr": {
        "intro": "Introduction",
        "takeaways": "Points clés",
        "contents": "Sommaire",
        "conclusion": "Conclusion",
        "further": "Pour aller plus loin",
        "faq": "Questions fréquentes",
        "video": "Regarder",
    },
    "de": {
        "intro": "Einleitung",
        "takeaways": "Das Wichtigste",
        "contents": "Inhalt",
        "conclusion": "Fazit",
        "further": "Weiterführende Links",
        "faq": "Häufige Fragen",
        "video": "Ansehen",
    },
    "it": {
        "intro": "Introduzione",
        "takeaways": "Punti chiave",
        "contents": "Indice",
        "conclusion": "Conclusione",
        "further": "Approfondimenti",
        "faq": "Domande frequenti",
        "video": "Guarda",
    },
    "pt": {
        "intro": "Introdução",
        "takeaways": "Pontos-chave",
        "contents": "Conteúdo",
        "conclusion": "Conclusão",
        "further": "Leituras recomendadas",
        "faq": "Perguntas frequentes",
        "video": "Assistir",
    },
    "nl": {
        "intro": "Inleiding",
        "takeaways": "Belangrijkste punten",
        "contents": "Inhoud",
        "conclusion": "Conclusie",
        "further": "Verder lezen",
        "faq": "Veelgestelde vragen",
        "video": "Bekijk",
    },
    "hi": {
        "intro": "परिचय",
        "takeaways": "मुख्य बातें",
        "contents": "विषय-सूची",
        "conclusion": "निष्कर्ष",
        "further": "आगे पढ़ें",
        "faq": "अक्सर पूछे जाने वाले प्रश्न",
        "video": "देखें",
    },
    "ja": {
        "intro": "はじめに",
        "takeaways": "要点",
        "contents": "目次",
        "conclusion": "まとめ",
        "further": "関連リンク",
        "faq": "よくある質問",
        "video": "動画",
    },
    "ar": {
        "intro": "مقدمة",
        "takeaways": "أهم النقاط",
        "contents": "المحتويات",
        "conclusion": "الخلاصة",
        "further": "قراءات إضافية",
        "faq": "الأسئلة الشائعة",
        "video": "شاهد",
    },
}


class Table(BaseModel):
    columns: list[str] = Field(default_factory=list)
    rows: list[list[str]] = Field(default_factory=list)


class StudioSection(BaseModel):
    heading: str
    paragraphs: list[str] = Field(default_factory=list)
    bullets: list[str] = Field(default_factory=list)
    table: Table | None = None
    quote: str = Field(
        default="", description="An optional short tip or callout; never attributed to a real person"
    )


class ImageBrief(BaseModel):
    placement: str = Field(description="'featured', or the heading of the section the image goes after")
    alt_text: str = Field(
        description="Plain description of the image for screen readers, under 125 characters"
    )
    prompt: str = Field(description="What the image should show, for an illustrator or image model")


class StudioDraft(PageDraft):
    """The writer's output for an article written from a template."""

    sections: list[StudioSection] = Field(default_factory=list)
    key_takeaways: list[str] = Field(default_factory=list)
    conclusion: str = ""
    cta_heading: str = ""
    cta_paragraph: str = ""
    image_briefs: list[ImageBrief] = Field(default_factory=list)


@dataclass
class RenderOptions:
    language: str = "en"
    key_takeaways: bool = True
    conclusion: bool = True
    faqs: bool = True
    tables: bool = True
    quotes: bool = True
    lists: bool = True
    cta_url: str = ""
    cta_text: str = ""
    allowed_links: set[str] = field(default_factory=set)
    required_links: list[tuple[str, str]] = field(default_factory=list)  # (url, anchor)
    video: dict | None = None  # {"id", "title"}


def clean(text: str) -> str:
    return " ".join((text or "").split())


def normalize_url(url: str) -> str:
    return url.strip().rstrip("/").lower()


def links_in(text: str) -> list[str]:
    return [m.group(2) for m in LINK.finditer(text or "")]


def keep_allowed_links(text: str, allowed: set[str]) -> str:
    """Drop every link whose address isn't in ``allowed``, keeping its words."""
    allowed_norm = {normalize_url(u) for u in allowed}

    def swap(m: re.Match) -> str:
        return m.group(0) if normalize_url(m.group(2)) in allowed_norm else m.group(1)

    return LINK.sub(swap, clean(text))


def strip_links(text: str) -> str:
    return LINK.sub(lambda m: m.group(1), text or "")


def _cell(text: str) -> str:
    return clean(text).replace("|", "/")


def table_markdown(table: Table) -> list[str]:
    columns = [_cell(c) for c in table.columns[:MAX_TABLE_COLUMNS] if clean(c)]
    if len(columns) < 2:
        return []
    rows = [r[: len(columns)] + [""] * (len(columns) - len(r)) for r in table.rows[:MAX_TABLE_ROWS] if r]
    if not rows:
        return []
    out = ["| " + " | ".join(columns) + " |", "|" + "---|" * len(columns)]
    out += ["| " + " | ".join(_cell(c) for c in row) + " |" for row in rows]
    return out + [""]


def _section(section: StudioSection, opts: RenderOptions) -> list[str]:
    lines = [f"## {clean(section.heading)}", ""]
    for paragraph in section.paragraphs:
        if clean(paragraph):
            lines += [keep_allowed_links(paragraph, opts.allowed_links), ""]
    if opts.lists and section.bullets:
        lines += [f"- {keep_allowed_links(b, opts.allowed_links)}" for b in section.bullets if clean(b)] + [
            ""
        ]
    if opts.tables and section.table:
        lines += table_markdown(section.table)
    if opts.quotes and clean(section.quote):
        lines += [f"> {clean(strip_links(section.quote))}", ""]
    return lines


def _lead(article: StudioDraft, opts: RenderOptions, labels: dict) -> list[str]:
    lines = [f"## {TLDR}", "", clean(strip_links(article.answer)), ""]
    if clean(article.introduction):
        lines += [f"## {labels['intro']}", "", clean(strip_links(article.introduction)), ""]
    takeaways = [clean(strip_links(t)) for t in article.key_takeaways if clean(t)]
    if opts.key_takeaways and takeaways:
        lines += [f"## {labels['takeaways']}", "", *(f"- {t}" for t in takeaways), ""]
    headings = [clean(s.heading) for s in article.sections if clean(s.heading)]
    if len(headings) >= MIN_SECTIONS_FOR_CONTENTS:
        lines += [f"## {labels['contents']}", "", *(f"- [{h}](#{anchor(h)})" for h in headings), ""]
    return lines


def _video(video: dict | None, labels: dict) -> list[str]:
    if not video:
        return []
    title = clean(video.get("title", "")).replace("[", "(").replace("]", ")") or "Video"
    return [f"**{labels['video']}:** [{title}](https://www.youtube.com/watch?v={video['id']})", ""]


def _missing_required(text: str, opts: RenderOptions) -> list[tuple[str, str]]:
    present = {normalize_url(u) for u in links_in(text)}
    return [(url, label) for url, label in opts.required_links if normalize_url(url) not in present]


def _tail(article: StudioDraft, opts: RenderOptions, labels: dict, body: str) -> list[str]:
    lines: list[str] = []
    if opts.conclusion and clean(article.conclusion):
        lines += [
            f"## {labels['conclusion']}",
            "",
            keep_allowed_links(article.conclusion, opts.allowed_links),
            "",
        ]
    if opts.cta_url:
        heading = clean(article.cta_heading) or clean(opts.cta_text) or "Next step"
        words = clean(strip_links(article.cta_paragraph))
        link = f"[{clean(opts.cta_text) or heading}]({opts.cta_url})"
        lines += [f"### {heading}", "", f"{words} {link}".strip(), ""]
    missing = _missing_required(body + "\n".join(lines), opts)
    if missing:
        lines += [f"## {labels['further']}", "", *(f"- [{a or u}]({u})" for u, a in missing), ""]
    return lines


def render_article(article: StudioDraft, opts: RenderOptions) -> str:
    """The article as page Markdown; links limited to ``opts.allowed_links`` (+ required, CTA)."""
    labels = LABELS.get(opts.language, LABELS["en"])
    body: list[str] = []
    for index, section in enumerate(article.sections):
        body += _section(section, opts)
        if index == 0:
            body += _video(opts.video, labels)
    lines = _lead(article, opts, labels) + body
    lines += _tail(article, opts, labels, "\n".join(body))
    out = "\n".join(lines).rstrip()
    if opts.faqs and article.faq:
        items = [{k: strip_links(v) for k, v in item.items()} for item in faq_items(article.faq)]
        block = faq_block(items)
        out += "\n\n" + block.replace(f"## {FAQ}", f"## {labels['faq']}", 1)
    return out + "\n"
