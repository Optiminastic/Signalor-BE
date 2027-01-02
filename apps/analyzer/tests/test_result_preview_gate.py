"""The seven-day preview as the API enforces it."""

from datetime import timedelta
from unittest import mock

from django.urls import reverse
from django.utils import timezone

from apps.accounts import result_preview
from apps.accounts.models import ResultPreview
from apps.analyzer.models import AnalysisRun
from apps.analyzer.onboarding_security import mint_token

from .test_result_gate import OWNER, SECRET_NAMES, ResultGateCase


class PreviewGateTests(ResultGateCase):
    def setUp(self):
        super().setUp()
        result_preview.start(OWNER, self.org.url)

    def code(self, response):
        return response.json().get("code") if response.status_code == 403 else None

    def test_blurred_rows_are_real_during_the_preview(self):
        with self.enforced():
            body = self.get("competitor-list-create").json()
        assert [row["name"] for row in body] == SECRET_NAMES

    def test_a_locked_section_can_be_read_but_not_used(self):
        url = reverse("analyzer:backlink-orders", kwargs={"slug": self.run.slug})
        with self.enforced():
            assert self.code(self.client.get(url)) != "feature_locked"
            assert self.code(self.client.post(url, {})) == "feature_locked"

    def test_the_paid_tools_stay_locked(self):
        with self.enforced():
            assert self.code(self.get("content-pages")) == "feature_locked"

    def test_everything_hides_again_when_it_ends(self):
        ResultPreview.objects.update(started_at=timezone.now() - timedelta(days=7))
        with self.enforced():
            body = self.get("competitor-list-create").json()
            assert self.code(self.get("backlink-orders")) == "feature_locked"
        assert all(row["locked"] is True for row in body[3:])


class PreviewStartTests(ResultGateCase):
    def analyze(self, email):
        with self.enforced(), mock.patch("apps.analyzer.views.runs.start_analysis_task"):
            token = mint_token("127.0.0.1")
            return self.client.post(
                reverse("analyzer:start-analysis"),
                {"url": "https://fresh.in", "email": email, "run_type": "single_page"},
                format="json",
                HTTP_X_ONBOARDING_TOKEN=token,
            )

    def test_the_first_free_analysis_starts_the_seven_days(self):
        response = self.analyze("fresh@fresh.in")
        assert response.status_code == 201, response.content
        assert AnalysisRun.objects.filter(email="fresh@fresh.in").exists()
        assert result_preview.ends_at("fresh@fresh.in") is not None
