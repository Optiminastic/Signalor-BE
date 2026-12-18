"""A Content Studio draft's Markdown as HTML for a CMS.

Only the writer's own format is understood: ``##`` and ``###`` headings, paragraphs,
``- `` lists, ``**bold**`` and ``[text](link)``. Every character is escaped first, so
edited text can never inject markup, and links are limited to http(s) and ``#anchors``.
"""

from __future__ import annotations

import html
import re

from .content_page import anchor

_INLINE = re.compile(r"\*\*(.+?)\*\*|\[([^\]]+)\]\(([^)\s]+)\)")
_HEADING = re.compile(r"^(#{2,3})\s+(.+)$")
_SAFE_HREF = re.compile(r"^(#|https?://)", re.IGNORECASE)


def _inline(text: str) -> str:
    """Escaped text with ``**bold**`` and ``[links](url)`` turned into tags."""
    out: list[str] = []
    last = 0
    for match in _INLINE.finditer(text):
        out.append(html.escape(text[last : match.start()]))
        if match.group(1) is not None:
            out.append(f"<strong>{html.escape(match.group(1))}</strong>")
        else:
            label, href = html.escape(match.group(2)), match.group(3)
            out.append(f'<a href="{html.escape(href)}">{label}</a>' if _SAFE_HREF.match(href) else label)
        last = match.end()
    out.append(html.escape(text[last:]))
    return "".join(out)


def _block(lines: list[str]) -> str:
    """One run of consecutive non-blank lines: a heading, a list or a paragraph."""
    if len(lines) == 1 and (heading := _HEADING.match(lines[0])):
        level, text = len(heading.group(1)), heading.group(2).strip()
        return f'<h{level} id="{html.escape(anchor(text))}">{_inline(text)}</h{level}>'
    if all(line.startswith("- ") for line in lines):
        return "<ul>" + "".join(f"<li>{_inline(line[2:].strip())}</li>" for line in lines) + "</ul>"
    return f"<p>{_inline(' '.join(line.strip() for line in lines))}</p>"


def draft_html(markdown: str) -> str:
    """The draft's Markdown as HTML; empty for an empty draft."""
    blocks: list[list[str]] = [[]]
    for line in (markdown or "").splitlines():
        if line.strip():
            heading = _HEADING.match(line)
            if heading and blocks[-1]:
                blocks.append([])
            blocks[-1].append(line)
            if heading:
                blocks.append([])
        elif blocks[-1]:
            blocks.append([])
    return "".join(_block(b) for b in blocks if b)
