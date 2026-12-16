"""Regression tests for the pre-launch audit's findings #01-#03 (Site Audit -> actions).

Each case is a real report: a page with 13 H1s flagged "Missing H1", working images flagged
"Broken Image (406)", and a 170 ms page flagged slow while the Website tab showed 170 ms.
"""

from django.test import SimpleTestCase

from apps.analyzer.site_audit import mapping, rules

PAGE = "https://ltm.com/enterprise-application-sap"


def _job(codoseo_pages: list[dict], librecrawl_issues: list[dict]) -> dict:
    return {
        "codoseo": {
            "status": "done",
            "checks": {
                "h1_multiple": {"severity": "notice", "category": "OnPage"},
                "images_missing_alt": {"severity": "notice", "category": "Content"},
                "slow_response": {"severity": "notice", "category": "Technical"},
            },
            "pages": codoseo_pages,
        },
        "librecrawl": {"status": "done", "issues": librecrawl_issues},
    }


def _issue(name: str, pages: list[str], **extra) -> dict:
    return {"issue": name, "type": "error", "pages": pages, "examples": [], "refused": 0, **extra}


def _page(url: str, *, issues: list[str] | None = None, h1: list[str] | None = None, ms: float = 100) -> dict:
    return {"url": url, "status": 200, "response_ms": ms, "h1": h1 or ["Title"], "issues": issues or []}


def _codes(job: dict) -> dict[str, dict]:
    return {r["finding_code"]: r for r in mapping.recommendations(job)}


class H1Tests(SimpleTestCase):
    """#01: a page with 13 H1s is "Multiple H1s", never "Missing H1"."""

    def setUp(self):
        thirteen = [f"Heading {n}" for n in range(13)]
        self.recs = _codes(
            _job(
                [_page(PAGE, issues=["h1_multiple"], h1=thirteen)],
                [_issue("Missing H1 Tag", [PAGE])],
            )
        )

    def test_librecrawls_missing_h1_is_dropped_when_codoseo_ran(self):
        self.assertNotIn("sa:h1_missing", self.recs)
        self.assertFalse(any("librecrawl" in code for code in self.recs))

    def test_multiple_h1s_with_the_count_as_evidence(self):
        rec = self.recs["sa:h1_multiple"]
        self.assertEqual(rec["title"], "Some pages have more than one main heading")
        self.assertIn(f"{PAGE}: 13 H1 headings", rec["description"])
        self.assertIn("<h2>", rec["action"])

    def test_librecrawls_h1_check_is_kept_when_codoseo_failed(self):
        job = _job([], [_issue("Missing H1 Tag", [PAGE])])
        job["codoseo"]["status"] = "error"
        self.assertTrue(any(code.startswith("sa:librecrawl:") for code in _codes(job)))


class OverlappingH1ReportTests(SimpleTestCase):
    """#09: three tools reporting "no H1" / "many H1s" are two findings, not three or more."""

    def setUp(self):
        none, many = "https://ltm.com/no-heading", "https://ltm.com/many-headings"
        job = _job(
            [
                {**_page(none), "h1": [], "issues": ["h1_missing"]},
                _page(many, issues=["h1_multiple"], h1=["a", "b", "c"]),
            ],
            [_issue("Missing H1 Tag", [none]), _issue("Multiple H1 Tags", [many])],
        )
        job["codoseo"]["checks"]["h1_missing"] = {"severity": "warning", "category": "OnPage"}
        job["siteone"] = {
            "status": "done",
            "findings": [
                {"aplCode": "h1-none", "status": "WARNING", "text": "5 page(s) without <h1> heading"},
                {"aplCode": "h1-many", "status": "WARNING", "text": "31 page(s) with multiple <h1>"},
            ],
        }
        self.recs = _codes(job)

    def test_there_is_one_missing_h1_and_one_multiple_h1_finding(self):
        h1 = {c for c in self.recs if "h1" in c and c != "sa:h1_duplicate"}
        self.assertEqual(h1, {"sa:h1_missing", "sa:h1_multiple"})

    def test_no_tool_specific_copy_of_either_is_left(self):
        self.assertFalse([c for c in self.recs if c.startswith(("sa:siteone:", "sa:librecrawl:"))])

    def test_missing_h1_keeps_the_page_with_zero_tags_and_not_the_multi_h1_page(self):
        text = self.recs["sa:h1_missing"]["description"]
        self.assertIn("https://ltm.com/no-heading", text)
        self.assertNotIn("https://ltm.com/many-headings", text)


class ImageTests(SimpleTestCase):
    """#02: 406 is our request being refused, not a broken image."""

    def setUp(self):
        self.recs = _codes(
            _job(
                [],
                [
                    _issue("Broken Image (406)", ["https://ltm.com/unitrax"], refused=1),
                    _issue("Broken Image (404)", ["https://ltm.com/a", "https://ltm.com/a"]),
                ],
            )
        )

    def test_refused_images_are_a_separate_manual_low_priority_item(self):
        rec = self.recs["sa:bot_blocked"]
        self.assertEqual(rec["priority"], "low")
        self.assertFalse(mapping.is_code_fixable("sa:bot_blocked"))
        self.assertEqual(rec["affected_pages"], ["https://ltm.com/unitrax"])

    def test_real_broken_images_are_medium_with_unique_pages(self):
        rec = self.recs["sa:broken_image"]
        self.assertEqual(rec["priority"], "medium")
        self.assertEqual(rec["affected_pages"], ["https://ltm.com/a"])
        self.assertEqual(rec["description"].splitlines()[0], "Found on 1 page.")


class SpeedTests(SimpleTestCase):
    """#03: one measurement (CodoSEO's, as the Website tab shows), Google's bands, manual."""

    def setUp(self):
        self.recs = _codes(
            _job(
                [
                    _page("https://ltm.com/", ms=170, issues=["slow_response"]),
                    _page("https://ltm.com/cyber-security", ms=5099),
                    _page("https://ltm.com/data", ms=1200),
                ],
                [_issue("Slow Response Time", ["https://ltm.com/"])],
            )
        )

    def test_only_pages_over_800_ms_slowest_first(self):
        rec = self.recs["sa:slow_response"]
        self.assertEqual(rec["affected_pages"], ["https://ltm.com/cyber-security", "https://ltm.com/data"])
        self.assertIn("5,099 ms", rec["description"])

    def test_poor_response_is_high_priority_and_never_auto_fixable(self):
        self.assertEqual(self.recs["sa:slow_response"]["priority"], "high")
        self.assertFalse(mapping.is_code_fixable("sa:slow_response"))
        self.assertGreaterEqual(self.recs["sa:slow_response"]["estimated_minutes"], 60)

    def test_needs_improvement_only_is_low_priority(self):
        recs = _codes(_job([_page("https://ltm.com/", ms=1200)], []))
        self.assertEqual(recs["sa:slow_response"]["priority"], rules.response_priority(1200))
        self.assertEqual(recs["sa:slow_response"]["priority"], "low")

    def test_librecrawls_speed_check_is_dropped(self):
        self.assertFalse(any("librecrawl" in code for code in self.recs))


class MergeAndCopyTests(SimpleTestCase):
    def setUp(self):
        self.recs = _codes(
            _job(
                [_page("https://x.com/a", issues=["images_missing_alt"])],
                [
                    _issue("Images Without Alt Text", ["https://x.com/a", "https://x.com/b"]),
                    _issue(
                        "Broken External Links",
                        ["https://x.com/c", "https://x.com/d"],
                        refused_pages=["https://x.com/c"],
                    ),
                    _issue("Something New", ["https://x.com/e"]),
                ],
            )
        )

    def test_two_engines_reporting_one_issue_make_one_action(self):
        rec = self.recs["sa:images_missing_alt"]
        self.assertEqual(rec["affected_pages"], ["https://x.com/a", "https://x.com/b"])

    def test_pages_the_server_refused_are_dropped(self):
        self.assertEqual(self.recs["sa:external_links_broken"]["affected_pages"], ["https://x.com/d"])

    def test_no_engine_names_or_internal_ids_in_customer_text(self):
        for rec in self.recs.values():
            text = " ".join(
                [rec["title"], rec["description"], rec["action"], rec["why"], str(rec["evidence"])]
            )
            for internal in ("LibreCrawl", "CodoSEO", "SiteOne", "sa:", "Fix: "):
                self.assertNotIn(internal, text)

    def test_unknown_issues_get_real_steps_not_an_echo_of_the_title(self):
        rec = self.recs["sa:librecrawl:something-new"]
        self.assertEqual(rec["action"], mapping.GENERIC_FIX)

    def test_every_catalogue_rule_has_steps_and_valid_values(self):
        for kind, rule in rules.RULES.items():
            self.assertTrue(rule.steps, kind)
            self.assertIn(rule.priority, rules.XP_BY_PRIORITY, kind)
            self.assertIn(rule.pillar, mapping.RATIONALE, kind)
            self.assertLessEqual(len(f"sa:{kind}"), mapping.FINDING_CODE_MAX, kind)


class CodeFixableTests(SimpleTestCase):
    def test_answers_only_for_site_audit_codes(self):
        self.assertIsNone(mapping.is_code_fixable("no_h1"))
        self.assertTrue(mapping.is_code_fixable("sa:h1_missing"))
        self.assertFalse(mapping.is_code_fixable("sa:http5xx"))
        self.assertTrue(mapping.is_code_fixable("sa:lighthouse:image-alt"))
        self.assertFalse(mapping.is_code_fixable("sa:siteone:dns-x"))

    def test_the_agent_gate_follows_the_catalogue(self):
        from apps.remediation.services.fixable import is_agent_fixable

        self.assertFalse(is_agent_fixable("sa:slow_response"))
        self.assertTrue(is_agent_fixable("sa:title_missing"))
