"""#14: upload a pre-launch Excel wireframe, get it back with rewrites in place and the layout untouched.

Run: python manage.py test apps.analyzer.tests.test_wireframe_enhance --settings=config.settings.test
"""

from io import BytesIO
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from openpyxl import Workbook, load_workbook
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun
from apps.analyzer.services.page_section_audit import BlockEdit, SectionPlan, SectionsPlan
from apps.growth_agent.services.execution.safety import SafetyVerdict
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"
SVC = "apps.analyzer.services.page_section_audit"
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
HERO = "Comfortable rooms by the sea for a short stay\nBook a stay"


def workbook() -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.append(["Section", "Copy"])
    ws.append(["Hero", HERO])
    out = BytesIO()
    wb.save(out)
    return out.getvalue()


def plan(new_text: str) -> SectionsPlan:
    return SectionsPlan(
        sections=[
            SectionPlan(
                section=0,
                gap="Misses the words buyers search for: sea view rooms, Bandra.",
                primary=["sea view rooms"],
                local=["Bandra"],
                edits=[BlockEdit(block=0, new_text=new_text)],
            )
        ]
    )


GOOD = "Comfortable [[p:sea view rooms]] in [[l:Bandra]] for a short stay"


class WireframeApiTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url=self.org.url, email=OWNER, status="complete"
        )
        self.url = f"/api/analyzer/runs/s/{self.run.slug}/content/wireframe/"
        self.client = APIClient()

    def upload(self, *, data=None, name="home.xlsx", email=OWNER, sections=None, verdict=None):
        body = {"email": email}
        if data is not None:
            body["file"] = SimpleUploadedFile(name, data, content_type=XLSX)
        with (
            mock.patch(f"{SVC}.list_pages_for_run", return_value=[]),
            mock.patch(f"{SVC}.ask_structured", return_value=sections) as ask,
            mock.patch(f"{SVC}.fact_check_text", return_value=verdict or SafetyVerdict(True, ())),
        ):
            res = self.client.post(self.url, body, format="multipart")
        return res, ask

    def test_owner_gets_the_workbook_back_with_the_rewrite_and_a_note(self):
        res, _ = self.upload(data=workbook(), sections=plan(GOOD))
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res["Content-Type"], XLSX)
        self.assertIn("home-enhanced.xlsx", res["Content-Disposition"])
        ws = load_workbook(BytesIO(res.content)).active
        self.assertEqual(ws["B2"].value, "Comfortable sea view rooms in Bandra for a short stay\nBook a stay")
        self.assertEqual(ws["C1"].value, "Signalor note")
        self.assertIn("sea view rooms", ws["C2"].value)

    def test_a_rewrite_that_invents_a_number_is_dropped(self):
        bad = "Comfortable [[p:sea view rooms]] from 5000 rupees for a short stay"
        res, _ = self.upload(data=workbook(), sections=plan(bad))
        self.assertEqual(res.status_code, 200)
        ws = load_workbook(BytesIO(res.content)).active
        self.assertEqual(ws["B2"].value, HERO)
        self.assertIsNone(ws["C1"].value)

    def test_fact_check_findings_come_back_on_their_own_sheet(self):
        verdict = SafetyVerdict(False, ("'Bandra' is not stated on the page.",))
        res, _ = self.upload(data=workbook(), sections=plan(GOOD), verdict=verdict)
        wb = load_workbook(BytesIO(res.content))
        self.assertIn("Signalor checks", wb.sheetnames)
        self.assertEqual(wb["Signalor checks"]["A2"].value, "'Bandra' is not stated on the page.")

    def test_a_stranger_cannot_use_it(self):
        res, ask = self.upload(data=workbook(), sections=plan(GOOD), email=STRANGER)
        self.assertEqual(res.status_code, 404)
        ask.assert_not_called()

    def test_a_missing_or_wrong_file_is_refused_before_any_ai_call(self):
        for data, name in ((None, "x.xlsx"), (b"x", "notes.txt"), (b"not a workbook", "x.xlsx")):
            res, ask = self.upload(data=data, name=name, sections=plan(GOOD))
            self.assertEqual(res.status_code, 400, name)
            self.assertIn("detail", res.json())
            ask.assert_not_called()

    def test_a_too_large_file_is_refused(self):
        with mock.patch("apps.analyzer.draft_views.WIREFRAME_MAX_BYTES", 10):
            res, ask = self.upload(data=workbook(), sections=plan(GOOD))
        self.assertEqual(res.status_code, 413)
        ask.assert_not_called()
