"""Plain language for every Site Audit action: catalogue, tool matching, noise, AI fallback, rewording."""

import re
from unittest import mock

from django.test import TestCase

from apps.analyzer.models import AnalysisRun, PlainWording, Recommendation, UserAction
from apps.analyzer.site_audit import mapping, rules, tool_kinds, wording
from apps.analyzer.site_audit.reword_existing import reword_existing
from apps.analyzer.site_audit.rule import DEV_STEP
from apps.organizations.models import Organization

OWNER = "owner@acme.com"
RSS = 'Add RSS/Atom feed and link it in <head> with <link rel="alternate" type="application/rss+xml"> for AI discovery'
# Developer words that must never reach the owner-facing label, reason or owner steps.
JARGON = re.compile(
    r"[<>`]|robots\.txt|JSON-LD|schema\b|\bH1\b|canonical|noindex|meta tag|TTFB|RSS|Atom", re.I
)
WHY_COLUMN = Recommendation._meta.get_field("why").max_length


class CatalogueTests(TestCase):
    def test_every_entry_reads_plainly_and_fits_its_columns(self):
        for kind, rule in rules.RULES.items():
            owner_steps = [s for s in rule.steps if not s.startswith(DEV_STEP)]
            for text in (rule.label, rule.why, *owner_steps):
                self.assertIsNone(JARGON.search(text), f"{kind}: {text}")
            self.assertLessEqual(len(rule.why), WHY_COLUMN, kind)
            self.assertTrue(owner_steps, kind)

    def test_every_tool_kind_has_an_entry(self):
        kinds = set(tool_kinds.LIGHTHOUSE_KIND.values())
        for patterns in (tool_kinds.GEO_KIND, tool_kinds.SITEONE_KIND, tool_kinds.LIBRECRAWL_TEXT_KIND):
            kinds |= {kind for _p, kind in patterns}
        self.assertEqual(kinds - set(rules.RULES), set())


class ToolKindTests(TestCase):
    def test_the_feedback_examples_match(self):
        self.assertEqual(tool_kinds.kind_for("geo", "", RSS), "news_feed_missing")
        stuffing = "Keyword stuffing detected: 'business' at 2.6% density — diversify vocabulary"
        self.assertEqual(tool_kinds.kind_for("geo", "", stuffing), "keyword_overuse")

    def test_raw_geo_lines_get_a_plain_name(self):
        lines = {
            "⚠️ AKAMAI blocks AI crawlers: GPTBot, OAI-SearchBot. Configure your CDN.": "ai_bots_blocked",
            "⚠️ Content requires JavaScript to render (25 words in raw HTML).": "needs_javascript",
            "[G-LINKS] Links are not crawlable <a href> elements (JS routes or none)": "links_not_crawlable",
            "[G-SNIPPET] data-nosnippet hides 11% of the page text": "text_hidden_from_previews",
            "[G-SITEMAP] No robots.txt, no declared sitemap": "sitemap_missing",
            "[G-CANONICAL] No rel=canonical: Google picks the canonical on its own": "canonical_missing",
        }
        for line, kind in lines.items():
            with self.subTest(line):
                self.assertEqual(tool_kinds.kind_for("geo", "k", line), kind)

    def test_lighthouse_matches_by_audit_id(self):
        self.assertEqual(tool_kinds.kind_for("lighthouse", "speed-index", "Speed Index"), "slow_page_load")
        self.assertIsNone(tool_kinds.kind_for("lighthouse", "brand-new-audit", "Something"))

    def test_informational_findings_are_noise(self):
        for text in (
            "External URLs - 32 external URL(s) found",
            "Redirects - 2 redirect(s) found",
            "Loaded robots.txt for domain 'x.com': status code 200",
            "HTTP headers - found 41 unique headers",
        ):
            self.assertTrue(tool_kinds.is_noise("siteone", text), text)
        self.assertFalse(tool_kinds.is_noise("siteone", "45 page(s) do not support Brotli compression."))


GEO_JOB = {
    "geo": {
        "status": "done",
        "report": {"url": "https://acme.com/", "recommendations_by_category": {"signals": [RSS]}},
    },
    "siteone": {
        "status": "done",
        "findings": [
            {
                "aplCode": "external-urls",
                "status": "WARNING",
                "text": "External URLs - 32 external URL(s) found",
            }
        ],
    },
}


class MappingTests(TestCase):
    def test_a_tool_finding_takes_the_plain_wording_and_keeps_the_detail(self):
        recs = {r["finding_code"]: r for r in mapping.recommendations(GEO_JOB)}
        self.assertEqual(list(recs), ["sa:news_feed_missing"])  # the informational SiteOne finding is gone
        rec = recs["sa:news_feed_missing"]
        self.assertEqual(rec["title"], "Add a news feed to your website")
        self.assertIn("Ask your web developer", rec["action"])
        self.assertIn(f"{DEV_STEP}publish an RSS or Atom feed", rec["action"])
        self.assertIn(f"Technical detail: {RSS}", rec["description"])


def _rec(
    code="sa:siteone:widget-x", title="12 page(s) with a widget problem", description="Found on 1 page."
):
    return {"finding_code": code, "title": title, "description": description, "action": "", "why": ""}


GOOD_ANSWER = {
    "label": "Some pages have a widget problem",
    "why": "Broken widgets make pages harder to use.",
    "steps": ["Ask your web developer to fix the widgets."],
    "developer": "repair the widget markup.",
}


class WordingTests(TestCase):
    def test_saved_wording_is_reused_without_asking_the_model(self):
        PlainWording.objects.create(
            finding_code="sa:siteone:widget-x", label="Plain", why="Why.", steps=["Do it."]
        )
        with mock.patch.object(wording, "_ask") as ask:
            (rec,) = wording.reword([_rec()])
        ask.assert_not_called()
        self.assertEqual(rec["title"], "Plain")
        self.assertEqual(rec["action"], "1. Do it.")
        self.assertIn("Technical detail: 12 page(s) with a widget problem", rec["description"])

    def test_a_new_finding_is_asked_once_and_saved(self):
        with mock.patch.object(
            wording, "_ask", return_value={"sa:siteone:widget-x": wording._valid(GOOD_ANSWER)}
        ):
            (rec,) = wording.reword([_rec()])
        self.assertEqual(rec["title"], GOOD_ANSWER["label"])
        self.assertTrue(rec["action"].endswith(f"{DEV_STEP}repair the widget markup."))
        self.assertTrue(PlainWording.objects.filter(finding_code="sa:siteone:widget-x").exists())

    def test_wording_that_names_a_site_is_never_kept(self):
        self.assertIsNone(wording._valid({**GOOD_ANSWER, "label": "Fix the widget on acme.com"}))
        self.assertIsNone(wording._valid({**GOOD_ANSWER, "steps": ["Open https://x.io/a"]}))
        self.assertIsNone(wording._valid({**GOOD_ANSWER, "why": "x" * 400}))

    def test_a_model_failure_keeps_the_tool_wording(self):
        with mock.patch.object(wording, "_ask", side_effect=RuntimeError("down")):
            (rec,) = wording.reword([_rec()])
        self.assertEqual(rec["title"], "12 page(s) with a widget problem")
        self.assertFalse(PlainWording.objects.exists())

    def test_catalogue_findings_never_reach_the_model(self):
        with mock.patch.object(wording, "_ask") as ask:
            wording.reword([_rec(code="sa:h1_missing", title="Some pages have no main heading")])
        ask.assert_not_called()


class RewordExistingTests(TestCase):
    def setUp(self):
        org = Organization.objects.create(name="Acme", owner_email=OWNER)
        self.run = AnalysisRun.objects.create(organization=org, url="https://acme.com", email=OWNER)

    def _rec(self, code, title, status=UserAction.ActionStatus.PENDING):
        rec = Recommendation.objects.create(
            analysis_run=self.run,
            finding_code=code,
            title=title,
            description="Found on 1 page.",
            action="x",
            pillar="technical",
            category="technical",
            priority="low",
        )
        UserAction.objects.create(
            user_email=OWNER,
            analysis_run=self.run,
            recommendation=rec,
            action_type="add_structure",
            title=title,
            description="Found on 1 page.",
            status=status,
        )
        return rec

    def test_old_wording_is_replaced_on_recommendations_and_open_actions(self):
        old = self._rec("sa:h1_missing", "Pages have no H1 heading")
        rss = self._rec("sa:geo:add-rss-atom-feed-and-link-it-in-head-wi", RSS)
        totals = reword_existing(use_ai=False)
        self.assertEqual(totals.reworded, 2)
        old.refresh_from_db(), rss.refresh_from_db()
        self.assertEqual(old.title, "Some pages have no main heading")
        self.assertEqual(rss.finding_code, "sa:news_feed_missing")
        self.assertEqual(UserAction.objects.get(recommendation=rss).title, "Add a news feed to your website")

    def test_informational_findings_go_unless_someone_started_them(self):
        self._rec("sa:siteone:external-urls", "External URLs - 32 external URL(s) found")
        kept = self._rec(
            "sa:siteone:redirects", "Redirects - 2 redirect(s) found", UserAction.ActionStatus.IN_PROGRESS
        )
        totals = reword_existing(use_ai=False)
        self.assertEqual(totals.removed, 2)
        self.assertEqual(list(Recommendation.objects.values_list("id", flat=True)), [kept.id])
        self.assertEqual(UserAction.objects.count(), 1)

    def test_two_rows_of_one_kind_become_one(self):
        self._rec(
            "sa:geo:create-ai-faq-json", "Create /ai/faq.json with structured FAQ for AI search visibility"
        )
        self._rec(
            "sa:geo:create-ai-service-json", "Create /ai/service.json to describe service capabilities for AI"
        )
        totals = reword_existing(use_ai=False)
        self.assertEqual((totals.reworded, totals.merged), (1, 1))
        self.assertEqual(Recommendation.objects.filter(finding_code="sa:ai_info_files").count(), 1)

    def test_a_dry_run_changes_nothing(self):
        rec = self._rec("sa:h1_missing", "Pages have no H1 heading")
        reword_existing(dry_run=True, use_ai=False)
        rec.refresh_from_db()
        self.assertEqual(rec.title, "Pages have no H1 heading")
