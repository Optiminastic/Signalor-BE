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
                    "sa:h1_missing",
                    "sa:http4xx",
                    "sa:description_missing",
                    "sa:images_missing_alt",
                    "sa:organization_markup_missing",
                ]
            ),
        )

    def test_severity_sets_priority_and_effort(self):
        self.assertEqual(self.recs["sa:http4xx"]["priority"], "high")
        self.assertEqual(self.recs["sa:h1_missing"]["priority"], "medium")
        self.assertEqual(self.recs["sa:h1_missing"]["estimated_minutes"], 15)

    def test_pillars_follow_the_kind_of_issue(self):
        self.assertEqual(self.recs["sa:h1_missing"]["pillar"], "content")
        self.assertEqual(self.recs["sa:http4xx"]["pillar"], "technical")
        self.assertEqual(self.recs["sa:description_missing"]["pillar"], "content")
        self.assertEqual(self.recs["sa:organization_markup_missing"]["pillar"], "schema")

    def test_affected_pages_and_fix_text_are_kept(self):
        self.assertEqual(self.recs["sa:h1_missing"]["affected_pages"], ["https://x.com/", "https://x.com/a"])
        org = self.recs["sa:organization_markup_missing"]
        self.assertEqual(org["title"], "Your site doesn't describe your business in a form machines can read")
        self.assertIn("Technical detail: Add Organization schema", org["description"])

    def test_issues_on_refused_pages_and_ok_findings_are_dropped(self):
        self.assertFalse(any("slow" in c for c in self.recs))
        self.assertFalse(any("ok-" in c for c in self.recs))

    def test_codes_are_stable_when_counts_change(self):
        def codes(count: int) -> list[str]:
            issue = {
                "issue": f"{count} page(s) with a widget problem",
                "type": "error",
                "pages": ["https://x.com/a"],
                "examples": [],
            }
            job = {**JOB, "librecrawl": {"status": "done", "issues": [issue]}}
            return [r["finding_code"] for r in mapping.recommendations(job) if "widget" in r["finding_code"]]

        self.assertEqual(len(codes(12)), 1)
        self.assertEqual(codes(12), codes(13))

    def test_a_count_only_finding_with_no_page_to_name_is_not_an_action(self):
        job = {
            **JOB,
            "siteone": {
                "status": "done",
                "findings": [
                    {
                        "aplCode": "pages-with-x",
                        "status": "CRITICAL",
                        "text": "12 page(s) with a widget problem",
                    }
                ],
            },
        }
        codes = [r["finding_code"] for r in mapping.recommendations(job)]
        self.assertFalse([c for c in codes if "widget" in c])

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

    def test_competitor_url_prefers_the_reported_domain(self):
        job = {
            **JOB,
            "overview": {
                **JOB["overview"],
                "leaderboard": [
                    {"name": "Profound", "is_you": False, "visibility": 25.0, "domain": "tryprofound.com"}
                ],
            },
        }
        self.assertEqual(mapping.competitors(job)[0]["url"], "https://tryprofound.com")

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


PROMPTS_RESULT = {
    "prompts": [
        {
            "prompt": "best hosting for next.js",
            "intent": "best/top lists",
            "answers": {
                "ChatGPT": {
                    "position": 2,
                    "excerpt": "Vercel and Netlify...",
                    "sources": ["https://acme.com/a", "https://dev.to/x"],
                },
                "Claude": {"position": None, "excerpt": "Netlify...", "sources": []},
                "Gemini": {"error": "timeout"},
            },
            "google": [{"query": "q1", "position": None}, {"query": "q2", "position": 4}],
        },
        {"prompt": "how to deploy", "intent": "use cases", "answers": {}, "google": []},
    ]
}


class PromptAnswersTests(SimpleTestCase):
    def test_prompts_keep_ai_answers_and_drop_google_search_results(self):
        out = mapping.prompt_answers({"prompts": {"status": "done", "result": PROMPTS_RESULT}})
        self.assertEqual(len(out), 1)  # a prompt with no answers is skipped
        p = out[0]
        self.assertEqual((p["prompt"], p["intent"]), ("best hosting for next.js", "transactional"))
        self.assertEqual(
            [a["engine"] for a in p["answers"]], ["chatgpt", "claude"]
        )  # failed Gemini dropped; Google search results are not AI answers
        self.assertEqual(p["answers"][0]["sources"], ["https://acme.com/a", "https://dev.to/x"])

    def test_intent_mapping(self):
        self.assertEqual(mapping._intent("comparisons"), "transactional")
        self.assertEqual(mapping._intent("use cases"), "informational")


class CodoseoDetailTests(SimpleTestCase):
    def test_keeps_score_checks_and_page_fields(self):
        job = {
            **JOB,
            "codoseo": {
                **JOB["codoseo"],
                "report": {"health_score": 96, "checks_passed": 37, "checks_total": 44, "x": 1},
            },
        }
        d = mapping.codoseo_detail(job)
        self.assertEqual(d["report"], {"health_score": 96, "checks_passed": 37, "checks_total": 44})
        self.assertEqual(
            d["checks"]["http4xx"],
            {"title": "Page returns a 4xx error", "severity": "critical", "category": "Response"},
        )
        self.assertEqual([p["url"] for p in d["pages"]], ["https://x.com/", "https://x.com/a"])
        self.assertEqual(d["pages"][1]["issues"], ["h1_missing", "http4xx"])

    def test_none_when_codoseo_did_not_finish(self):
        self.assertIsNone(mapping.codoseo_detail({**JOB, "codoseo": {"status": "error"}}))


GEO_REPORT = {
    "url": "https://x.com",
    "score": 78,
    "band": "good",
    "score_breakdown": {"robots": 14, "llms": 5, "schema": 0, "negative_penalty": -3, "brand_entity": -1},
    "score_max": {"robots": 14, "llms": 6, "schema": 14, "brand_entity": 12},
    "cdn_check": {
        "bot_results": [
            {"bot": "GPTBot", "status": 200, "blocked": False, "challenge_detected": False},
            {"bot": "ClaudeBot", "status": 403, "blocked": True, "challenge_detected": True},
        ]
    },
    "checks": {
        "robots_txt": {"details": {"found": True, "bots_allowed": ["GPTBot"], "bots_blocked": ["ClaudeBot"]}},
        "llms_txt": {
            "details": {
                "found": True,
                "sections_count": 11,
                "links_count": 112,
                "word_count": 1610,
                "has_full": False,
                "validation_warnings": [],
            }
        },
    },
    "recommendations": ["Add Organization schema"],
}


class GeoDetailTests(SimpleTestCase):
    def test_ai_readiness_score_parts_bots_llms_and_fixes(self):
        d = mapping.geo_detail({"geo": {"status": "done", "report": GEO_REPORT}})
        self.assertEqual((d["score"], d["band"]), (78, "good"))
        # Parts in display order, only those with a maximum; negative points shown as 0.
        self.assertEqual(
            d["parts"],
            [
                {"key": "robots", "points": 14, "max": 14},
                {"key": "llms", "points": 5, "max": 6},
                {"key": "schema", "points": 0, "max": 14},
                {"key": "brand_entity", "points": 0, "max": 12},
            ],
        )
        self.assertEqual(
            d["bots"][1], {"bot": "ClaudeBot", "status": 403, "blocked": True, "challenge": True}
        )
        self.assertEqual(d["robots"]["bots_blocked"], ["ClaudeBot"])
        self.assertEqual(d["robots"]["bots_missing"], [])
        self.assertEqual(d["llms_txt"]["sections_count"], 11)
        self.assertEqual(
            d["recommendations"], ["Your site doesn't describe your business in a form machines can read"]
        )

    def test_none_when_geo_did_not_finish(self):
        self.assertIsNone(mapping.geo_detail({"geo": {"status": "error"}}))

    def test_penalty_makes_the_parts_add_up_to_the_score(self):
        # Shown parts: 14 + 5 + 0 + 0 = 19; the score is 16, so 3 points were taken off.
        report = {
            **GEO_REPORT,
            "score": 16,
            "negative_signals": {
                "has_broken_links": True,
                "broken_links_count": 2,
                "is_thin_content": True,
                "has_author_signal": True,
            },
        }
        d = mapping.geo_detail({"geo": {"status": "done", "report": report}})
        self.assertEqual(d["penalty"], {"points": -3, "reasons": ["2 broken links", "Thin content"]})

    def test_no_penalty_when_the_parts_already_add_up(self):
        report = {**GEO_REPORT, "score": 19}
        d = mapping.geo_detail({"geo": {"status": "done", "report": report}})
        self.assertEqual(d["penalty"], {"points": 0, "reasons": []})


class CountOnlyFindingPagesTests(SimpleTestCase):
    """SiteOne says "3 page(s) without a meta description" and names none: the crawl does."""

    def job(self, pages, crawl_status="done"):
        return {
            "codoseo": {"status": crawl_status, "checks": {}, "pages": pages},
            "siteone": {
                "status": "done",
                "findings": [
                    {"aplCode": "meta", "status": "WARNING", "text": "3 page(s) without a meta description"}
                ],
            },
        }

    def affected(self, job):
        recs = {r["finding_code"]: r for r in mapping.recommendations(job)}
        return recs["sa:description_missing"]["affected_pages"]

    def test_names_the_pages_whose_description_is_empty(self):
        pages = [
            {"url": "https://x.com/", "status": 200, "meta_description": "A real summary", "issues": []},
            {"url": "https://x.com/a", "status": 200, "meta_description": "", "issues": []},
            {"url": "https://x.com/b", "status": 200, "meta_description": None, "issues": []},
        ]
        self.assertEqual(self.affected(self.job(pages)), ["https://x.com/a", "https://x.com/b"])

    def test_skips_pages_that_did_not_load(self):
        pages = [{"url": "https://x.com/gone", "status": 404, "meta_description": "", "issues": []}]
        self.assertEqual(self.affected(self.job(pages)), [])

    def test_leaves_the_finding_alone_when_the_crawl_did_not_finish(self):
        pages = [{"url": "https://x.com/a", "status": 200, "meta_description": "", "issues": []}]
        self.assertEqual(self.affected(self.job(pages, crawl_status="failed")), [])


class CountOnlyLengthTests(SimpleTestCase):
    """SiteOne says "33 page(s) with a title outside the recommended 10-60 characters"."""

    LONG = "A very long page title that goes on and on well past the sixty characters allowed"

    def job(self, titles, librecrawl=()):
        pages = [
            {"url": f"https://x.com/{i}", "status": 200, "title": title, "issues": []}
            for i, title in enumerate(titles)
        ]
        text = "33 page(s) with a title outside the recommended 10-60 characters"
        return {
            "codoseo": {"status": "done", "checks": {}, "pages": pages},
            "siteone": {
                "status": "done",
                "findings": [{"aplCode": "title", "status": "NOTICE", "text": text}],
            },
            "librecrawl": {"status": "done", "issues": list(librecrawl)},
        }

    def found(self, job):
        return {r["finding_code"]: r for r in mapping.recommendations(job)}

    def test_lists_every_page_with_its_title_and_counts_the_same_pages(self):
        rec = self.found(self.job([self.LONG] * 52 + ["Short", "A title that is fine", ""]))[
            "sa:title_length"
        ]
        self.assertEqual(len(rec["affected_pages"]), 53)
        self.assertEqual(rec["evidence"]["pages"], 53)
        self.assertIn("Found on 53 pages.", rec["description"])
        self.assertEqual(rec["evidence"]["values"][52]["value"], "Short")

    def test_is_not_repeated_when_too_long_already_lists_the_pages(self):
        pages = ["https://x.com/0"]
        too_long = {"issue": "Title Too Long", "type": "warning", "pages": pages, "examples": []}
        self.assertEqual(list(self.found(self.job([self.LONG], [too_long]))), ["sa:title_too_long"])
        both = self.found(self.job([self.LONG, self.LONG], [too_long]))
        self.assertEqual(set(both), {"sa:title_too_long", "sa:title_length"})

    def test_is_left_out_when_the_crawl_shows_no_such_page(self):
        self.assertEqual(self.found(self.job(["A title that is fine"])), {})
