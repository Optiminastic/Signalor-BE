"""The white-label monthly report (GET runs/s/<slug>/report/qbr/)."""

from datetime import timedelta
from unittest import mock

from django.test import TestCase
from django.utils import timezone

from apps.analyzer.models import AnalysisRun, PlanDeliverable, PromptResult, PromptTrack
from apps.analyzer.services import qbr_report
from apps.analyzer.tests.auth_helpers import signed_in
from apps.organizations.models import Organization

OWNER = "owner@brand.in"


class QbrCase(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://brand.in", email=OWNER, brand_name="Brand", organization=self.org, status="complete"
        )
        track = PromptTrack.objects.create(analysis_run=self.run, prompt_text="best 3d store")
        PromptResult.objects.create(
            prompt_track=track, engine="chatgpt", response_text="Brand is great", brand_mentioned=True
        )

    def deliverable(self, title, status, live_days_ago=None):
        live_at = timezone.now() - timedelta(days=live_days_ago) if live_days_ago is not None else None
        return PlanDeliverable.objects.create(
            organization=self.org,
            title=title,
            pillar="technical",
            owner="client_dev",
            status=status,
            live_at=live_at,
        )


class ContextTests(QbrCase):
    def test_lists_only_deliverables_that_went_live_in_the_period(self):
        self.deliverable("Fixed H1", PlanDeliverable.Status.LIVE_TRACKING, live_days_ago=3)
        self.deliverable("Old fix", PlanDeliverable.Status.LIVE_TRACKING, live_days_ago=90)
        ctx = qbr_report.build_context(self.run)
        self.assertEqual([d.title for d in ctx["went_live"]], ["Fixed H1"])

    def test_next_steps_are_the_deliverables_not_yet_live(self):
        self.deliverable("Live one", PlanDeliverable.Status.IMPACT_VERIFIED, live_days_ago=1)
        self.deliverable("Still to do", PlanDeliverable.Status.AWAITING_CLIENT)
        ctx = qbr_report.build_context(self.run)
        self.assertEqual([d.title for d in ctx["next_steps"]], ["Still to do"])

    def test_prepared_by_is_trimmed_and_capped(self):
        self.assertEqual(qbr_report.clean_prepared_by("  Acme   Agency  "), "Acme Agency")
        self.assertEqual(len(qbr_report.clean_prepared_by("x" * 500)), qbr_report.BRAND_NAME_MAX)
        self.assertEqual(qbr_report.clean_prepared_by(None), "")

    def test_kpi_rows_carry_value_and_change(self):
        ctx = qbr_report.build_context(self.run)
        self.assertEqual(
            [k["label"] for k in ctx["kpis"]],
            ["AI visibility", "Share of voice", "Citation share", "Sentiment"],
        )


class ViewTests(QbrCase):
    def url(self):
        return f"/api/analyzer/runs/s/{self.run.slug}/report/qbr/"

    def test_returns_a_pdf_with_the_agency_name(self):
        with signed_in(OWNER):
            with mock.patch("apps.analyzer.views.qbr.render_pdf", wraps=qbr_report.render_pdf) as render:
                response = self.client.get(self.url(), {"prepared_by": "Acme Agency"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))
        self.assertEqual(render.call_args.args[0]["prepared_by"], "Acme Agency")

    def test_another_owner_cannot_download_it(self):
        with signed_in("intruder@else.com"):
            response = self.client.get(self.url())
        self.assertEqual(response.status_code, 404)
