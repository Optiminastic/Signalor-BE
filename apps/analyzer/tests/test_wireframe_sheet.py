"""Pre-launch Excel wireframes for the Page Enhancer: read the copy, write rewrites back, keep the layout.

Run: python manage.py test apps.analyzer.tests.test_wireframe_sheet --settings=config.settings.test
"""

from io import BytesIO

from django.test import SimpleTestCase
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font

from apps.analyzer.services import wireframe_sheet
from apps.analyzer.services.wireframe_sheet import WireframeError


def workbook(rows, *, header=("Section", "Copy"), extra_sheet=False) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "Home"
    ws.append(list(header))
    for row in rows:
        ws.append(list(row))
    if extra_sheet:
        wb.create_sheet("Notes").append(["leave me alone"])
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


ROWS = [
    ("Hero", "Rooms by the sea\nBook a stay"),
    ("Why us", "- Quiet street\n- Sea view\n- Free breakfast"),
]


class ReadTests(SimpleTestCase):
    def test_each_row_becomes_a_section_and_each_line_a_block(self):
        wf = wireframe_sheet.read_wireframe(workbook(ROWS))
        self.assertEqual([s.heading for s in wf.sections], ["Hero", "Why us"])
        self.assertEqual([b["text"] for b in wf.sections[0].blocks], ["Rooms by the sea", "Book a stay"])

    def test_a_bulleted_cell_is_a_list_and_keeps_its_shape(self):
        wf = wireframe_sheet.read_wireframe(workbook(ROWS))
        self.assertEqual(wf.sections[0].format, "prose")
        self.assertEqual(wf.sections[1].format, "list")
        self.assertEqual([b["text"] for b in wf.sections[1].blocks][0], "Quiet street")

    def test_header_names_are_found_in_any_order_and_case(self):
        wf = wireframe_sheet.read_wireframe(
            workbook([("Rooms by the sea", "Hero")], header=("body", "HEADING"))
        )
        self.assertEqual(wf.sections[0].heading, "Hero")

    def test_a_sheet_without_the_two_headers_says_what_to_add(self):
        with self.assertRaisesMessage(WireframeError, "Section"):
            wireframe_sheet.read_wireframe(workbook(ROWS, header=("A", "B")))

    def test_empty_and_formula_cells_are_skipped(self):
        wf = wireframe_sheet.read_wireframe(
            workbook([("Hero", ""), ("Total", "=SUM(1,2)"), ("Why us", "Quiet")])
        )
        self.assertEqual([s.heading for s in wf.sections], ["Why us"])

    def test_a_file_that_is_not_a_workbook_is_refused(self):
        with self.assertRaisesMessage(WireframeError, "Excel"):
            wireframe_sheet.read_wireframe(b"not a spreadsheet")

    def test_an_oversized_wireframe_is_refused(self):
        rows = [(f"S{i}", f"Copy {i}") for i in range(wireframe_sheet.MAX_SECTIONS + 1)]
        with self.assertRaisesMessage(WireframeError, str(wireframe_sheet.MAX_SECTIONS)):
            wireframe_sheet.read_wireframe(workbook(rows))

    def test_a_wireframe_with_no_copy_is_refused(self):
        with self.assertRaisesMessage(WireframeError, "no copy"):
            wireframe_sheet.read_wireframe(workbook([("Hero", "")]))


def result(index, edits, gap="Missing local words"):
    return {"index": index, "edits": edits, "gap": gap}


class WriteTests(SimpleTestCase):
    def test_only_the_edited_line_changes(self):
        wf = wireframe_sheet.read_wireframe(workbook(ROWS))
        out = wireframe_sheet.write_wireframe(
            wf, [result(0, [{"block": 0, "proposed": "Sea view rooms in Bandra"}])]
        )
        ws = load_workbook(BytesIO(out)).active
        self.assertEqual(ws["B2"].value, "Sea view rooms in Bandra\nBook a stay")
        self.assertEqual(ws["B3"].value, "- Quiet street\n- Sea view\n- Free breakfast")

    def test_a_bullet_is_kept_on_an_edited_list_item(self):
        wf = wireframe_sheet.read_wireframe(workbook(ROWS))
        out = wireframe_sheet.write_wireframe(
            wf, [result(1, [{"block": 1, "proposed": "Sea view over Bandra Bay"}])]
        )
        ws = load_workbook(BytesIO(out)).active
        self.assertEqual(ws["B3"].value.splitlines()[1], "- Sea view over Bandra Bay")

    def test_layout_styles_merges_and_other_sheets_survive(self):
        raw = BytesIO(workbook(ROWS, extra_sheet=True))
        wb = load_workbook(raw)
        wb["Home"]["B2"].font = Font(bold=True, color="FF0000")
        wb["Home"].column_dimensions["B"].width = 55
        wb["Home"].merge_cells("D1:E1")
        out_raw = BytesIO()
        wb.save(out_raw)
        wf = wireframe_sheet.read_wireframe(out_raw.getvalue())
        out = wireframe_sheet.write_wireframe(
            wf, [result(0, [{"block": 0, "proposed": "Sea view rooms in Bandra"}])]
        )
        ws = load_workbook(BytesIO(out))["Home"]
        self.assertTrue(ws["B2"].font.bold)
        self.assertEqual(ws.column_dimensions["B"].width, 55)
        self.assertIn("D1:E1", [str(r) for r in ws.merged_cells.ranges])
        self.assertEqual(load_workbook(BytesIO(out))["Notes"]["A1"].value, "leave me alone")

    def test_the_note_column_explains_only_the_rows_that_changed(self):
        wf = wireframe_sheet.read_wireframe(workbook(ROWS))
        out = wireframe_sheet.write_wireframe(
            wf, [result(0, [{"block": 0, "proposed": "Sea view rooms"}]), result(1, [])]
        )
        ws = load_workbook(BytesIO(out)).active
        self.assertEqual(ws["C1"].value, wireframe_sheet.NOTE_HEADER)
        self.assertEqual(ws["C2"].value, "Missing local words")
        self.assertIsNone(ws["C3"].value)

    def test_no_edits_returns_the_same_copy(self):
        wf = wireframe_sheet.read_wireframe(workbook(ROWS))
        out = wireframe_sheet.write_wireframe(wf, [result(0, []), result(1, [])])
        ws = load_workbook(BytesIO(out)).active
        self.assertEqual(ws["B2"].value, "Rooms by the sea\nBook a stay")
        self.assertIsNone(ws["C1"].value)
