"""Website > Health and the Overview's Site errors read the findings Actions are made of
(pre-launch audit #08): readable issue labels, a link to each issue's action, one source."""

from django.test import TestCase
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, Recommendation, UserAction
from apps.analyzer.site_audit.mapping import check_finding_code, check_label
from apps.organizations.models import Organization

OWNER = "owner@brand.in"

CRAWL = {
    "report": {"health_score": 80, "checks_passed": 10, "checks_total": 12},
    "checks": {
        "h1_multiple": {"title": None, "severity": "warning", "category": "content"},
        "links_to_redirect": {"title": None, "severity": "notice", "category": "links"},
        "weird_new_check": {"title": "A brand new check", "severity": "notice", "category": "x"},
        "redirected": {"title": "Redirected", "severity": "notice", "category": "links"},
    },
    "pages": [{"url": "https://brand.in/", "issues": ["h1_multiple", "links_to_redirect"]}],
}
ERRORS = {
    "pages_crawled": 54,
    "counts": {"critical": 1, "warning": 1, "notice": 0},
    "top": [{"severity": "critical", "source": "LibreCrawl", "text": "Broken Image (406)", "pages": 3}],
    "broken_links": 0,
    "redirects": 2,
    "security": 0,
}


class LabelTests(TestCase):
    def test_catalogued_checks_take_the_catalogue_label(self):
        self.assertNotIn("_", check_label("h1_multiple"))
        self.assertNotIn("_", check_label("images_missing_alt"))

    def test_unknown_checks_use_their_title_then_words_never_the_raw_id(self):
        self.assertEqual(check_label("weird_new_check", "A brand new check"), "A brand new check")
        self.assertEqual(check_label("weird_new_check"), "Weird new check")

    def test_finding_codes_match_the_actions(self):
        self.assertEqual(check_finding_code("h1_multiple"), "sa:h1_multiple")
        self.assertEqual(check_finding_code("weird_new_check"), "sa:codoseo:weird_new_check")
        self.assertIsNone(check_finding_code("redirected"))


class ViewTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Brand", url="https://brand.in", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(
            url="https://brand.in",
            email=OWNER,
            organization=self.org,
            status="complete",
            site_audit={"errors": ERRORS, "details": {"codoseo": CRAWL}},
        )
        self.client = APIClient()

    def rec(self, code, title, priority, pages):
        return Recommendation.objects.create(
            analysis_run=self.run,
            pillar="technical",
            category="technical",
            priority=priority,
            title=title,
            description="d",
            action="a",
            finding_code=code,
            evidence={"pages": pages},
        )

    def test_health_checks_carry_label_code_and_action(self):
        rec = self.rec("sa:h1_multiple", "Pages have more than one H1", "medium", 1)
        action = UserAction.objects.create(
            user_email=OWNER,
            analysis_run=self.run,
            recommendation=rec,
            action_type="add_structure",
            title=rec.title,
        )
        crawl = self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/site-audit/codoseo/").data["codoseo"]
        h1 = crawl["checks"]["h1_multiple"]
        self.assertEqual(h1["action_id"], action.id)
        self.assertEqual(h1["finding_code"], "sa:h1_multiple")
        self.assertNotIn("_", h1["label"])
        self.assertIsNone(crawl["checks"]["links_to_redirect"]["action_id"])
        self.assertIsNone(crawl["checks"]["redirected"]["finding_code"])

    def test_another_brands_action_is_never_linked(self):
        other = Organization.objects.create(name="Other", url="https://o.in", owner_email="x@o.in")
        other_run = AnalysisRun.objects.create(url="https://o.in", email="x@o.in", organization=other)
        rec = Recommendation.objects.create(
            analysis_run=other_run, pillar="t", category="t", priority="low", title="t",
            description="d", action="a", finding_code="sa:h1_multiple",
        )  # fmt: skip
        UserAction.objects.create(
            user_email="x@o.in",
            analysis_run=other_run,
            recommendation=rec,
            action_type="add_structure",
            title="t",
        )
        crawl = self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/site-audit/codoseo/").data["codoseo"]
        self.assertIsNone(crawl["checks"]["h1_multiple"]["action_id"])

    def test_site_errors_list_the_same_findings_as_actions(self):
        self.rec("sa:slow_response", "Pages respond slowly", "high", 4)
        self.rec("sa:h1_multiple", "Pages have more than one H1", "medium", 1)
        errors = self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/site-audit/").data["overview"][
            "errors"
        ]
        self.assertEqual(
            [t["text"] for t in errors["top"]], ["Pages respond slowly", "Pages have more than one H1"]
        )
        self.assertEqual(errors["counts"], {"critical": 1, "warning": 1, "notice": 0})
        self.assertEqual(errors["pages_crawled"], 54)  # the crawl's own counts stay
        self.assertNotIn("Broken Image (406)", [t["text"] for t in errors["top"]])

    def test_site_errors_unchanged_when_the_run_has_no_findings(self):
        errors = self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/site-audit/").data["overview"][
            "errors"
        ]
        self.assertEqual(errors["top"][0]["text"], "Broken Image (406)")
