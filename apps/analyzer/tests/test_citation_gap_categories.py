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


class OpenSitesTests(_Base):
    """Reddit, YouTube or a university are cited too: shown by kind, never as a target."""

    def setUp(self):
        super().setUp()
        self._prompt("best crm", cites=["g2.com", "stackexchange.com", "youtube.com", "reddit.com"])
        self._prompt("what is a crm", cites=["wikipedia.org", "mit.edu"])

    def report(self):
        with patch("apps.analyzer.services.domain_categories._classify_in_background"):
            return cg.report_for_run(self.run, verify=False)

    def test_they_are_listed_with_their_category_apart_from_the_targets(self):
        report = self.report()
        # Reddit is open to a request (backlink_requests.askable), so it is a target.
        self.assertEqual([t["domain"] for t in report["targets"]], ["g2.com", "reddit.com"])
        kinds = {s["domain"]: s["category"] for s in report["open_sites"]}
        self.assertEqual(set(kinds), {"stackexchange.com", "youtube.com", "wikipedia.org", "mit.edu"})
        self.assertEqual(kinds["stackexchange.com"], "forums")
        self.assertEqual(kinds["youtube.com"], "video")

    def test_they_do_not_count_as_gaps_or_lost_prompts(self):
        summary = self.report()["summary"]
        self.assertEqual((summary["total"], summary["prompts_lost"]), (2, 1))

    def test_nothing_about_them_can_be_bought_or_requested(self):
        for site in self.report()["open_sites"]:
            self.assertEqual(set(site), {"domain", "prompts_won", "citations", "example_url", "category"})
