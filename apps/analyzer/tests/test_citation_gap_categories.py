"""Citation gaps carry the kind of site each domain is, so the list can be grouped by type."""

from unittest.mock import patch

from apps.analyzer.models import DomainCategory
from apps.analyzer.services import citation_gaps as cg
from apps.analyzer.tests.test_citation_gaps import _Base


class GapCategoryTests(_Base):
    def setUp(self):
        super().setUp()
        for i in range(2):
            self._prompt(f"best crm {i}", cites=["g2.com", "forbes.com", "unknown-blog.io"])

    def report(self):
        with (
            patch.object(cg, "_verify_all"),
            patch("apps.analyzer.services.domain_categories._classify_in_background") as bg,
        ):
            return cg.report_for_run(self.run, verify=False), bg

    def by_domain(self, report):
        return {t["domain"]: t["category"] for t in report["targets"]}

    def test_well_known_sites_get_their_category_from_rules(self):
        report, _ = self.report()
        cats = self.by_domain(report)
        self.assertEqual(cats["g2.com"], "reviews")
        self.assertEqual(cats["forbes.com"], "news")

    def test_a_stored_label_is_used_for_an_unlisted_site(self):
        DomainCategory.objects.create(domain="unknown-blog.io", category="blogs", source="model")
        report, _ = self.report()
        self.assertEqual(self.by_domain(report)["unknown-blog.io"], "blogs")
        self.assertEqual(report["summary"]["pending_categories"], 0)

    def test_an_unlabelled_site_is_null_and_starts_labelling_in_the_background(self):
        report, background = self.report()
        self.assertIsNone(self.by_domain(report)["unknown-blog.io"])
        self.assertEqual(report["summary"]["pending_categories"], 1)
        background.assert_called_once()

    def test_a_categories_failure_does_not_lose_the_list(self):
        with (
            patch.object(cg, "_verify_all"),
            patch(
                "apps.analyzer.services.domain_categories.categories_for",
                side_effect=RuntimeError("boom"),
            ),
        ):
            report = cg.report_for_run(self.run, verify=False)
        self.assertEqual(len(report["targets"]), 3)
        self.assertTrue(all(t["category"] is None for t in report["targets"]))
