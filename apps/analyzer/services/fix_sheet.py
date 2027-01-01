"""The list of fixes as an Excel file: one sheet, a summary, then a table per group."""

from __future__ import annotations

from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE, Cell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.worksheet import Worksheet

from . import fix_offer
from .fix_report import CONTENT, OFF_PAGE, ON_PAGE

PRICING_URL = "https://signalor.ai/pricing"
LOCKED_TEXT = "Included with a plan"

_NAMES = {ON_PAGE: "On-page", OFF_PAGE: "Off-page", CONTENT: "Content"}
_RED = "B5362A"
_SEVERITY_COLORS = {"critical": "B91C1C", "warning": "9A4708", "notice": "57524E"}
_HEAD_FILL = PatternFill("solid", fgColor="FBE6E2")
_LINE = Side(style="thin", color="E0DBD7")
_GRID = Border(left=_LINE, right=_LINE, top=_LINE, bottom=_LINE)
_TOP = Alignment(vertical="top", horizontal="left", wrap_text=True)
_ONE_LINE = Alignment(vertical="center", wrap_text=False)
# One set of widths for every table, since they stand under each other.
_WIDTHS = (12, 40, 50, 15, 44, 46, 56)
_FIX_COLUMNS = (
    "Severity",
    "Problem",
    "Page",
    "Pages affected",
    "Why it matters",
    "With signalor.ai",
    "Or do it yourself",
)
_SITE_COLUMNS = (
    "Questions",
    "Site AI used instead of you",
    "Get on it with signalor.ai",
)

_SUMMARY_COLUMNS = ("Fixes", "Where", "Start with", "Critical", "With signalor.ai")


class _Sheet:
    """Writes the sheet from top to bottom; ``row`` is the next empty one."""

    def __init__(self, sheet: Worksheet) -> None:
        self.sheet = sheet
        self.row = 1
        sheet.sheet_view.showGridLines = False
        for column, width in zip("ABCDEFG", _WIDTHS, strict=True):
            sheet.column_dimensions[column].width = width

    def cell(self, column: int, value: object, *, link: str = "") -> Cell:
        """One cell. Text from a crawled site is always text, never a formula Excel would run."""
        cell = self.sheet.cell(row=self.row, column=column)
        if isinstance(value, str):
            cell.value = ILLEGAL_CHARACTERS_RE.sub("", value)
            cell.data_type = "s"
        else:
            cell.value = value
        cell.alignment = _TOP
        if link:
            cell.hyperlink = link
            cell.font = Font(color=_RED, underline="single")
        return cell

    def line(self, text: str, *, size: int = 11, bold: bool = False, link: str = "") -> None:
        """Text over the full width, outside any table."""
        cell = self.cell(1, text, link=link)
        cell.alignment = _ONE_LINE
        if not link:
            cell.font = Font(size=size, bold=bold)
        self.row += 1

    def table_head(self, title: str, columns: tuple[str, ...]) -> None:
        self.row += 1
        self.line(title, size=14, bold=True)
        for number, name in enumerate(columns, start=1):
            cell = self.cell(number, name)
            cell.font, cell.fill, cell.border = Font(bold=True), _HEAD_FILL, _GRID
        self.row += 1

    def end_row(self, columns: int) -> None:
        for number in range(1, columns + 1):
            self.sheet.cell(row=self.row, column=number).border = _GRID
        self.row += 1


def _how(sheet: _Sheet, item: dict) -> None:
    """Why and how, once per problem: on the row of its first page."""
    sheet.cell(4, item["pages_total"] or None)
    sheet.cell(5, item["why"])
    sheet.cell(6, item["signalor"]).font = Font(bold=True)
    if item["locked"]:
        sheet.cell(7, LOCKED_TEXT, link=PRICING_URL)
        return
    sheet.cell(7, "\n".join(f"{n}. {step}" for n, step in enumerate(item["steps"], start=1)))


def _fixes(sheet: _Sheet, title: str, items: list[dict]) -> None:
    sheet.table_head(title, _FIX_COLUMNS)
    for item in items:
        _how(sheet, item)
        left = item["pages_total"] - len(item["pages"])
        rows = [(url, url) for url in item["pages"]] or [("", "")]
        if item["pages"] and left > 0:
            rows.append((f"and {left} more", ""))
        for text, link in rows:
            severity = sheet.cell(1, item["severity"].capitalize())
            severity.font = Font(bold=True, color=_SEVERITY_COLORS[item["severity"]])
            sheet.cell(2, item["title"])
            sheet.cell(3, text, link=link)
            sheet.end_row(len(_FIX_COLUMNS))


def _sites(sheet: _Sheet, title: str, context: dict) -> None:
    sheet.table_head(title, _SITE_COLUMNS)
    for site in context["sites"]:
        sheet.cell(1, site["prompts"])
        sheet.cell(2, site["domain"], link=f"https://{site['domain']}")
        sheet.cell(3, site["signalor"]).font = Font(bold=True)
        sheet.end_row(len(_SITE_COLUMNS))
    if context["sites_left"] > 0:
        sheet.cell(2, f"and {context['sites_left']} more")
        if not context["full"]:
            sheet.cell(3, LOCKED_TEXT, link=PRICING_URL)
        sheet.end_row(len(_SITE_COLUMNS))


def _intro(sheet: _Sheet, context: dict) -> None:
    sheet.line(f"Fixes for {context['brand']}", size=18, bold=True)
    checked = f"{context['site']}, checked {context['checked']:%d %b %Y}"
    if context["problems"]:
        checked += f", {context['problems']['pages_checked']} pages"
    sheet.line(checked)
    sheet.line("Open any page link to see the problem yourself.")
    if not context["full"]:
        sheet.line("Let signalor.ai fix these for you: see the plans", link=PRICING_URL)


def _our_part(group: dict, sites: int) -> str:
    """How much of a group signalor.ai takes off the customer's hands."""
    items = group["items"]
    ours = sum(item["signalor"] != fix_offer.RECHECK for item in items)
    parts = []
    if sites:
        parts.append(f"Get placed on or request {sites} {'site' if sites == 1 else 'sites'}")
    if ours and group["key"] != OFF_PAGE:
        parts.append(f"The agent prepares {ours} of {len(items)} for you to approve")
    return ". ".join(parts)


def _summary(sheet: _Sheet, context: dict) -> None:
    """Where the work is and what to start with, before the details."""
    sheet.table_head("Summary", _SUMMARY_COLUMNS)
    critical_total = 0
    for group in context["groups"]:
        sites = context["sites_total"] if group["key"] == OFF_PAGE else 0
        first = group["items"][0]["title"] if group["items"] else ""
        if sites:
            first = context["sites"][0]["domain"]
        critical = sum(item["severity"] == "critical" for item in group["items"])
        critical_total += critical
        row = (group["count"], _NAMES[group["key"]], first, critical, _our_part(group, sites))
        for column, value in enumerate(row, start=1):
            sheet.cell(column, value)
        sheet.end_row(len(_SUMMARY_COLUMNS))
    total = (sum(g["count"] for g in context["groups"]), "Total", "", critical_total)
    for column, value in enumerate(total, start=1):
        sheet.cell(column, value).font = Font(bold=True)
    sheet.end_row(len(_SUMMARY_COLUMNS))


def build_workbook(context: dict) -> bytes:
    """The Excel file for ``fix_report.sheet_context``."""
    book = Workbook()
    book.active.title = "Fixes"
    sheet = _Sheet(book.active)
    _intro(sheet, context)
    _summary(sheet, context)
    for group in context["groups"]:
        title = f"{_NAMES[group['key']]} ({group['count']})"
        if group["key"] == OFF_PAGE and context["sites"]:
            _sites(sheet, title, context)
            title = "Off-page, other fixes"
        if group["items"]:
            _fixes(sheet, title, group["items"])
    buffer = BytesIO()
    book.save(buffer)
    return buffer.getvalue()
