"""Article Markdown → HTML for platforms that take HTML (WordPress, Shopify).

Covers what the article renderer writes and what people type when editing:
headings, paragraphs, bullet and numbered lists, tables, quotes, links, bold
and italics. Everything is escaped first, so raw HTML in the text shows as
text, and only http(s) and same-page (#) addresses become links.
"""

from __future__ import annotations

import html
import re

from .content_page import anchor

_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_BULLET = re.compile(r"^\s*[-*+]\s+(.*)$")
_NUMBER = re.compile(r"^\s*\d+[.)]\s+(.*)$")
_QUOTE = re.compile(r"^>\s?(.*)$")
_TABLE_RULE = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_ITALIC = re.compile(r"(?<![*\w])\*(?!\s)(.+?)(?<!\s)\*(?![*\w])")
_SAFE_HREF = re.compile(r"^(https?://|#)", re.IGNORECASE)


def inline(text: str) -> str:
    """Escape, then add links, bold and italics."""
    out = html.escape(text.strip(), quote=True)

    def link(m: re.Match) -> str:
        words, href = m.group(1), html.unescape(m.group(2))
        if not _SAFE_HREF.match(href):
            return words
        target = "" if href.startswith("#") else ' target="_blank" rel="noopener"'
        return f'<a href="{html.escape(href, quote=True)}"{target}>{words}</a>'

    out = _LINK.sub(link, out)
    out = _BOLD.sub(r"<strong>\1</strong>", out)
    return _ITALIC.sub(r"<em>\1</em>", out)


def _cells(line: str) -> list[str]:
    return [c.strip() for c in line.strip().strip("|").split("|")]


def _table(lines: list[str]) -> str:
    head = "".join(f"<th>{inline(c)}</th>" for c in _cells(lines[0]))
    rows = "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in _cells(r)) + "</tr>" for r in lines[2:])
    return f"<table><thead><tr>{head}</tr></thead><tbody>{rows}</tbody></table>"


def _list(lines: list[str], pattern: re.Pattern, tag: str) -> str:
    items = "".join(f"<li>{inline(pattern.match(line).group(1))}</li>" for line in lines)
    return f"<{tag}>{items}</{tag}>"


def _block(lines: list[str]) -> str:
    """One block of consecutive non-blank lines."""
    first = lines[0]
    if m := _HEADING.match(first):
        level, text = len(m.group(1)), m.group(2).strip()
        heading = f'<h{level} id="{anchor(text)}">{inline(text)}</h{level}>'
        return heading + ("\n" + _block(lines[1:]) if len(lines) > 1 else "")
    if len(lines) >= 2 and "|" in first and _TABLE_RULE.match(lines[1].strip()):
        return _table(lines)
    if all(_BULLET.match(line) for line in lines):
        return _list(lines, _BULLET, "ul")
    if all(_NUMBER.match(line) for line in lines):
        return _list(lines, _NUMBER, "ol")
    if all(_QUOTE.match(line) for line in lines):
        return f"<blockquote><p>{inline(' '.join(_QUOTE.match(x).group(1) for x in lines))}</p></blockquote>"
    return f"<p>{'<br>'.join(inline(line) for line in lines)}</p>"


def markdown_to_html(markdown: str) -> str:
    blocks: list[list[str]] = [[]]
    for line in (markdown or "").replace("\r\n", "\n").split("\n"):
        if line.strip():
            blocks[-1].append(line)
        elif blocks[-1]:
            blocks.append([])
    return "\n".join(_block(b) for b in blocks if b)
