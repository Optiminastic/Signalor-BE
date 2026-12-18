"""Pre-launch Excel wireframes for the Page Enhancer.

A wireframe is an ``.xlsx`` with a header row naming a Section column and a Copy column.
Each row below it is one page section; each line of its Copy cell is one block of text.
Rewrites go back into the same cells, so the workbook's layout, styles, merged cells and
other sheets stay as they were. Cells that hold formulas or numbers are never touched.
"""

from __future__ import annotations

import re
from copy import copy
from dataclasses import dataclass, field
from io import BytesIO

from openpyxl import load_workbook
from openpyxl.worksheet.worksheet import Worksheet

from .page_sections import LIST, PROSE, Section

HEADING_NAMES = frozenset({"section", "heading", "title", "block", "label", "name"})
COPY_NAMES = frozenset({"copy", "content", "text", "body", "description", "draft"})
HEADER_SEARCH_ROWS = 5
MAX_SECTIONS = 30
NOTE_HEADER = "Signalor note"
NOTE_WIDTH = 42
CHECKS_SHEET = "Signalor checks"
CHECKS_HEADER = "Check these before using the new copy"
BULLET = re.compile(r"^(\s*)([-*•]\s+)")


class WireframeError(Exception):
    """The file cannot be used as a wireframe; the message tells the person what to change."""


@dataclass
class Wireframe:
    data: bytes
    sheet_title: str
    header_row: int
    copy_col: int
    sections: list[Section] = field(default_factory=list)
    rows: dict[int, int] = field(default_factory=dict)
    prefixes: dict[int, list[str]] = field(default_factory=dict)


def _header(ws: Worksheet) -> tuple[int, int, int]:
    """(row, heading column, copy column) of the header row, within the first few rows."""
    for row in ws.iter_rows(min_row=1, max_row=HEADER_SEARCH_ROWS):
        names = {str(c.value).strip().lower(): c.column for c in row if isinstance(c.value, str)}
        heading = next((col for n, col in names.items() if n in HEADING_NAMES), None)
        copy_col = next((col for n, col in names.items() if n in COPY_NAMES), None)
        if heading and copy_col and heading != copy_col:
            return row[0].row, heading, copy_col
    raise WireframeError('Add a header row with a "Section" column and a "Copy" column.')


def _section(index: int, heading: str, text: str) -> tuple[Section, list[str]]:
    lines = [ln for ln in text.splitlines() if ln.strip()]
    prefixes, blocks = [], []
    for i, line in enumerate(lines):
        bullet = BULLET.match(line)
        prefixes.append(bullet.group(0) if bullet else line[: len(line) - len(line.lstrip())])
        blocks.append({"index": i, "tag": "li" if bullet else "p", "text": line[len(prefixes[-1]) :].strip()})
    is_list = all(b["tag"] == "li" for b in blocks)
    label = f"List of {len(blocks)}" if is_list else "Copy"
    return Section(index, heading, blocks, LIST if is_list else PROSE, label), prefixes


def read_wireframe(data: bytes) -> Wireframe:
    """The wireframe's sections, read from the workbook's first sheet."""
    try:
        ws = load_workbook(BytesIO(data)).active
    except Exception as exc:
        raise WireframeError("That file is not an Excel workbook (.xlsx).") from exc
    header_row, heading_col, copy_col = _header(ws)
    wf = Wireframe(data=data, sheet_title=ws.title, header_row=header_row, copy_col=copy_col)
    for row in ws.iter_rows(min_row=header_row + 1):
        cell = row[copy_col - 1] if len(row) >= copy_col else None
        if cell is None or cell.data_type == "f" or not isinstance(cell.value, str) or not cell.value.strip():
            continue
        head = row[heading_col - 1].value if len(row) >= heading_col else None
        index = len(wf.sections)
        section, prefixes = _section(index, str(head or f"Row {cell.row}").strip(), cell.value)
        wf.sections.append(section)
        wf.rows[index] = cell.row
        wf.prefixes[index] = prefixes
    if not wf.sections:
        raise WireframeError("The wireframe has no copy to enhance.")
    if len(wf.sections) > MAX_SECTIONS:
        raise WireframeError(f"Keep a wireframe to {MAX_SECTIONS} sections or fewer per upload.")
    return wf


def _apply(wf: Wireframe, result: dict, ws: Worksheet) -> bool:
    section = wf.sections[result["index"]]
    edits = {e["block"]: e["proposed"] for e in result["edits"]}
    lines = [
        wf.prefixes[section.index][b["index"]] + edits.get(b["index"], b["text"]) for b in section.blocks
    ]
    ws.cell(row=wf.rows[section.index], column=wf.copy_col).value = "\n".join(lines)
    return True


def _add_checks(wb, issues: list[str]) -> None:
    """What the fact check could not support, on a sheet of its own so the layout stays as it was."""
    sheet = wb.create_sheet(CHECKS_SHEET)
    sheet.append([CHECKS_HEADER])
    for issue in issues:
        sheet.append([issue])
    sheet.column_dimensions["A"].width = 90


def write_wireframe(wf: Wireframe, results: list[dict], issues: list[str] | None = None) -> bytes:
    """The workbook with the rewrites in place and a note column saying what each change adds."""
    wb = load_workbook(BytesIO(wf.data))
    ws = wb[wf.sheet_title]
    note_col = ws.max_column + 1
    edited = [r for r in results if r["edits"]]
    for result in edited:
        _apply(wf, result, ws)
        note = ws.cell(row=wf.rows[result["index"]], column=note_col, value=result.get("gap") or "")
        note.alignment = copy(ws.cell(row=wf.rows[result["index"]], column=wf.copy_col).alignment)
    if edited:
        head = ws.cell(row=wf.header_row, column=note_col, value=NOTE_HEADER)
        head._style = copy(ws.cell(row=wf.header_row, column=wf.copy_col)._style)
        ws.column_dimensions[head.column_letter].width = NOTE_WIDTH
    if issues:
        _add_checks(wb, issues)
    out = BytesIO()
    wb.save(out)
    return out.getvalue()
