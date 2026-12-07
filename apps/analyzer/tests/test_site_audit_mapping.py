"""Site Audit job snapshot -> score, competitors, recommendations, Overview (pure mapping)."""

from django.test import SimpleTestCase

from apps.analyzer.site_audit import mapping

JOB = {
    "engines": ["codoseo", "siteone", "librecrawl", "lighthouse", "geo", "prompts"],
    "percent": 100,
    "finished": True,
    "elapsed": 93.2,
    "codoseo": {
        "status": "done",
        "checks": {
            "h1_missing": {"severity": "warning", "category": "OnPage", "title": "Page has no H1"},
            "http4xx": {"severity": "critical", "category": "Response", "title": "Page returns a 4xx error"},
        },
        "pages": [
            {"url": "https://x.com/", "issues": ["h1_missing"]},
            {"url": "https://x.com/a", "issues": ["h1_missing", "http4xx"]},
        ],
    },
    "siteone": {
        "status": "done",
        "findings": [
            {"aplCode": "skipped", "status": "CRITICAL", "text": "Skipped URLs - 537 skipped URLs found"},
            {"aplCode": "ok", "status": "OK", "text": "All good"},
        ],
    },
    "librecrawl": {
        "status": "done",
        "issues": [
            {
                "issue": "Missing Meta Description",
                "type": "error",
                "pages": ["https://x.com/b"],
                "examples": ["b: none"],
                "refused": 0,
            },
            {
                "issue": "Slow Response Time",
                "type": "warning",
                "pages": ["https://x.com/c"],
                "examples": [],
                "refused": 1,
            },
        ],
    },
    "lighthouse": {
        "status": "done",
        "failed": [
            {
                "id": "image-alt",
                "title": "Images lack alt text",
                "pages": ["https://x.com/"],
                "examples": [],
                "fix": "Add alt.",
            }
        ],
    },
    "geo": {
        "status": "done",
        "report": {
            "url": "https://x.com",
            "recommendations_by_category": {
                "schema": ["Add Organization schema — https://schema.org/Organization"]
            },
        },
    },
    "prompts": {"status": "done"},
    "overview": {
        "signalor": {"score": 61},
        "leaderboard": [
            {"name": "X", "is_you": True, "visibility": 0},
            {"name": "Otterly.AI", "is_you": False, "visibility": 43.8},
            {"name": "Profound", "is_you": False, "visibility": 25.0},
        ],
        "citations": {"sources": [{"domain": "otterly.ai"}, {"domain": "dev.to"}]},
    },
}


class RecommendationsTests(SimpleTestCase):
    def setUp(self):
        self.recs = {r["finding_code"]: r for r in mapping.recommendations(JOB)}

    def test_one_recommendation_per_finding_across_engines(self):
        self.assertEqual(
            sorted(self.recs),
            sorted(
                [
                    "sa:codoseo:h1_missing",
                    "sa:codoseo:http4xx",
                    "sa:siteone:skipped-skipped-urls-skipped-urls-found",
                    "sa:librecrawl:missing-meta-description",
                    "sa:lighthouse:image-alt",
                    "sa:geo:add-organization-schema",
                ]
            ),
        )

    def test_severity_sets_priority_and_effort(self):
        self.assertEqual(self.recs["sa:codoseo:http4xx"]["priority"], "high")
        self.assertEqual(self.recs["sa:codoseo:h1_missing"]["priority"], "medium")
        self.assertEqual(self.recs["sa:codoseo:h1_missing"]["estimated_minutes"], 15)

    def test_pillars_follow_the_kind_of_issue(self):
        self.assertEqual(self.recs["sa:codoseo:h1_missing"]["pillar"], "content")
        self.assertEqual(self.recs["sa:codoseo:http4xx"]["pillar"], "technical")
        self.assertEqual(self.recs["sa:librecrawl:missing-meta-description"]["pillar"], "content")
        self.assertEqual(self.recs["sa:geo:add-organization-schema"]["pillar"], "schema")

    def test_affected_pages_and_fix_text_are_kept(self):
        self.assertEqual(
            self.recs["sa:codoseo:h1_missing"]["affected_pages"], ["https://x.com/", "https://x.com/a"]
        )
        self.assertEqual(self.recs["sa:lighthouse:image-alt"]["action"], "Add alt.")
        self.assertEqual(self.recs["sa:geo:add-organization-schema"]["title"], "Add Organization schema")

    def test_issues_on_refused_pages_and_ok_findings_are_dropped(self):
        self.assertNotIn("sa:librecrawl:slow-response-time", self.recs)
        self.assertFalse(any("ok-" in c for c in self.recs))

    def test_codes_are_stable_when_counts_change(self):
        job = {
            **JOB,
            "siteone": {
                "status": "done",
                "findings": [
                    {
                        "aplCode": "skipped",
                        "status": "CRITICAL",
                        "text": "Skipped URLs - 12 skipped URLs found",
                    }
                ],
            },
        }
        codes = [r["finding_code"] for r in mapping.recommendations(job)]
        self.assertIn("sa:siteone:skipped-skipped-urls-skipped-urls-found", codes)

    def test_failed_engines_add_nothing(self):
        job = {**JOB, "lighthouse": {"status": "error", "failed": [{"id": "x", "title": "x"}]}}
        self.assertNotIn("sa:lighthouse:x", [r["finding_code"] for r in mapping.recommendations(job)])

    def test_codes_fit_the_column(self):
        long = {
            **JOB,
            "librecrawl": {
                "status": "done",
                "issues": [{"issue": "a" * 300, "type": "error", "pages": [], "examples": [], "refused": 0}],
            },
        }
        self.assertTrue(all(len(r["finding_code"]) <= 80 for r in mapping.recommendations(long)))


class CompetitorsScoreOverviewTests(SimpleTestCase):
    def test_competitors_exclude_the_brand_and_match_cited_sites(self):
        self.assertEqual(
            mapping.competitors(JOB),
            [
                {"name": "Otterly.AI", "url": "https://otterly.ai", "visibility": 43.8},
                {"name": "Profound", "url": "", "visibility": 25.0},
            ],
        )

    def test_progress(self):
        running = {
            "engines": ["lighthouse", "prompts"],
            "percent": 83,
            "lighthouse": {"status": "running"},
            "prompts": {"status": "done"},
        }
        self.assertEqual(mapping.progress(running), (83, "Running Lighthouse"))

    def test_overview_carries_engine_status_without_raw_output(self):
        ov = mapping.overview({**JOB, "lighthouse": {"status": "error", "error": "too slow", "failed": []}})
        self.assertEqual(ov["engines_status"]["lighthouse"], {"status": "error", "error": "too slow"})
        self.assertEqual(ov["signalor"]["score"], 61)
        self.assertNotIn("codoseo", ov)
