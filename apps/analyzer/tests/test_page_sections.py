"""Page Enhancer by section: content-only parsing, formats, markers, score, saving, access.

Run: python manage.py test apps.analyzer.tests.test_page_sections --settings=config.settings.test
"""

from unittest import mock

from django.test import SimpleTestCase, TestCase
from rest_framework.test import APIClient

from apps.analyzer.models import AnalysisRun, ContentPageAudit
from apps.analyzer.services import page_enhancer, page_section_audit
from apps.analyzer.services.page_section_audit import (
    BlockEdit,
    SectionPlan,
    SectionsPlan,
    page_score,
    parse_segments,
)
from apps.analyzer.services.page_sections import CARDS, FAQ, GRID, LIST, PROSE, parse_sections
from apps.analyzer.site_audit.client import SiteAuditBlocked, SiteAuditError
from apps.growth_agent.services.execution.safety import SafetyVerdict
from apps.organizations.models import Organization

OWNER, STRANGER = "owner@example.test", "stranger@example.test"
SVC = "apps.analyzer.services.page_section_audit"

PAGE = """<html><head><title>Bandra House</title><style>.hero{color:red}</style>
<script>window.track = function(){ return 'tracking code'; }</script></head><body>
<header><p>Header text that is long enough to count</p></header>
<nav><p>Navigation text that should be ignored entirely</p></nav>
<main>
  <h1>An Inspired Bandra Address</h1>
  <p>Bandra House is a boutique hotel on a quiet street.</p>
  <p>Our team will welcome you like family at every stay.</p>
  <h2>Rooms &amp; Suites</h2>
  <h3>Superior King</h3><p>A calm room with a king bed.</p>
  <h3>Lifestyle Suite</h3><p>A suite with a separate lounge.</p>
  <h3>Terrace Suite</h3><p>A suite with a private terrace.</p>
  <h2>Amenities</h2>
  <ul><li>All-day dining</li><li>Fitness centre</li><li>Rooftop pool</li></ul>
  <h2>Hotel information</h2>
  <dl><dt>Address</dt><dd>Turner Road, Bandra West</dd><dt>Check-in</dt><dd>2 pm</dd></dl>
  <h2>FAQs</h2>
  <p>Do you offer airport transfers?</p><p>Yes, on request.</p>
  <p>Is breakfast included?</p><p>Yes, with every room.</p>
</main>
<footer><p>Copyright notice that is long enough to count</p></footer>
</body></html>"""


class ParseSectionsTests(SimpleTestCase):
    def setUp(self):
        self.title, self.sections = parse_sections(PAGE)

    def test_reads_only_visible_content_never_css_js_or_chrome(self):
        text = " ".join(s.heading + " " + s.text for s in self.sections)
        for unwanted in ("color:red", "tracking code", "Navigation", "Header text", "Copyright"):
            self.assertNotIn(unwanted, text)

    def test_splits_at_headings_with_codes(self):
        self.assertEqual(
            [(s.code, s.heading) for s in self.sections],
            [
                ("S1", "An Inspired Bandra Address"),
                ("S2", "Rooms & Suites"),
                ("S3", "Amenities"),
                ("S4", "Hotel information"),
                ("S5", "FAQs"),
            ],
        )

    def test_detects_each_sections_format(self):
        self.assertEqual([s.format for s in self.sections], [PROSE, CARDS, LIST, GRID, FAQ])
        self.assertEqual(self.sections[0].format_label, "Prose (2 paragraphs)")
        self.assertIn("never merge them into prose", self.sections[1].guardrail)


class SegmentsAndScoreTests(SimpleTestCase):
    def test_markers_become_plain_segments_and_unknown_links_become_text(self):
        segments = parse_segments(
            "A [[p:boutique hotel in Bandra West]] on [[l:Turner Road]]; see [[k:rooms|/rooms]] "
            "or [[k:offers|https://evil.example/x]].",
            {"/rooms"},
        )
        kinds = [(s["kind"], s["text"]) for s in segments if s["kind"] != "text"]
        self.assertEqual(
            kinds,
            [("primary", "boutique hotel in Bandra West"), ("local", "Turner Road"), ("link", "rooms")],
        )
        self.assertEqual([s.get("path") for s in segments if s["kind"] == "link"], ["/rooms"])
        self.assertIn({"kind": "text", "text": "offers"}, segments)

    def test_score_is_share_of_targets_present(self):
        self.assertEqual(
            page_score(
                [{"targets_total": 4, "targets_present": 1}, {"targets_total": 0, "targets_present": 0}]
            ),
            25,
        )
        self.assertEqual(page_score([]), 100)


class SectionsApiTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url="https://bandra.example/", email=OWNER, status="complete"
        )
        self.client = APIClient()
        self.endpoint = f"/api/analyzer/runs/s/{self.run.slug}/content/sections/"

    def scan(self, plan, email=OWNER, url="https://bandra.example/"):
        with (
            mock.patch("apps.analyzer.services.page_enhancer._fetch_html", return_value=PAGE),
            mock.patch(f"{SVC}.brand_facts", return_value="facts"),
            mock.patch(f"{SVC}.display_name", return_value="Bandra House"),
            mock.patch(f"{SVC}.brand_card", return_value="card"),
            mock.patch(f"{SVC}.list_pages_for_run", return_value=[{"url": "https://bandra.example/rooms"}]),
            mock.patch(f"{SVC}.ask_structured", return_value=plan) as ask,
            mock.patch(f"{SVC}.fact_check_text", return_value=SafetyVerdict(True, ())),
        ):
            res = self.client.post(self.endpoint, {"email": email, "url": url}, format="json")
        return res, ask

    def plan(self):
        return SectionsPlan(
            sections=[
                SectionPlan(
                    section=0,
                    gap='Missing "boutique hotel in Bandra West" and "Turner Road".',
                    primary=["boutique hotel in Bandra West"],
                    local=["Turner Road"],
                    edits=[
                        BlockEdit(
                            block=1,
                            new_text="<p>Bandra House is a [[p:boutique hotel in Bandra West]] on [[l:Turner Road]], "
                            "near our [[k:rooms|/rooms]].",
                        )
                    ],
                )
            ]
        )

    def test_owner_scan_returns_sections_saves_and_scores(self):
        res, _ = self.scan(self.plan())
        self.assertEqual(res.status_code, 200)
        audit = res.json()["audit"]
        first = audit["sections"][0]
        self.assertEqual(first["code"], "S1")
        self.assertEqual(first["targets_total"], 2)
        self.assertEqual(first["targets_present"], 0)
        self.assertEqual(first["added"], {"primary": 1, "local": 1, "link": 1})
        self.assertEqual(
            first["edits"][0]["proposed"],
            "Bandra House is a boutique hotel in Bandra West on Turner Road, near our rooms.",
        )
        self.assertEqual(audit["score"], 0)
        self.assertTrue(
            ContentPageAudit.objects.filter(organization=self.org, url="https://bandra.example/").exists()
        )

        saved = self.client.get(self.endpoint, {"email": OWNER, "url": "https://bandra.example/"})
        self.assertEqual(saved.json()["audit"]["score"], 0)

    def test_stranger_cannot_scan_or_read(self):
        res, ask = self.scan(self.plan(), email=STRANGER)
        self.assertEqual(res.status_code, 404)
        ask.assert_not_called()
        read = self.client.get(self.endpoint, {"email": STRANGER, "url": "https://bandra.example/"})
        self.assertEqual(read.status_code, 404)

    def test_other_sites_are_refused(self):
        res, ask = self.scan(self.plan(), url="https://other.example/")
        self.assertEqual(res.status_code, 400)
        ask.assert_not_called()

    def test_pages_list_carries_saved_scores(self):
        self.scan(self.plan())
        with mock.patch(
            f"{SVC}.list_pages_for_run",
            return_value=[
                {"url": "https://bandra.example/", "path": "/"},
                {"url": "https://bandra.example/rooms", "path": "/rooms"},
            ],
        ):
            res = self.client.get(f"{self.endpoint}pages/", {"email": OWNER})
        self.assertEqual([p["score"] for p in res.json()["pages"]], [0, None])


class PageHtmlSourceTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url="https://bandra.example/", email=OWNER, status="complete"
        )

    def test_reads_through_the_connected_plugin_without_the_public_site(self):
        with (
            mock.patch(f"{SVC}.resolve_store_integration_for_run", return_value=object()),
            mock.patch(
                f"{SVC}.content_optimisation._fetch_via_plugin",
                return_value=("<h2>Rooms</h2><p>Sea-facing rooms on Turner Road.</p>", "Rooms & <Suites>", 7),
            ),
            mock.patch("apps.analyzer.services.page_enhancer._fetch_html") as public,
        ):
            title, sections = parse_sections(
                page_section_audit.page_html(self.run, "https://bandra.example/rooms")
            )
        public.assert_not_called()
        self.assertEqual(title, "Rooms & <Suites>")
        self.assertEqual(sections[0].heading, "Rooms")

    def test_falls_back_to_the_public_page_when_no_plugin(self):
        with (
            mock.patch(f"{SVC}.resolve_store_integration_for_run", return_value=None),
            mock.patch("apps.analyzer.services.page_enhancer._fetch_html", return_value=PAGE) as public,
        ):
            page_section_audit.page_html(self.run, "https://bandra.example/")
        public.assert_called_once()


class RenderedScanTests(TestCase):
    """With the Site Audit service set up, the scan reads the page in its headless Chromium."""

    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url="https://bandra.example/", email=OWNER, status="complete"
        )

    def read(self, client):
        with (
            mock.patch(f"{SVC}.renderer_configured", return_value=True),
            mock.patch(f"{SVC}.resolve_store_integration_for_run", return_value=None),
            mock.patch("apps.analyzer.services.page_enhancer._fetch_html") as public,
            mock.patch(f"{SVC}.SiteAuditClient.from_settings", return_value=client),
        ):
            return page_section_audit.page_html(self.run, "https://bandra.example/"), public

    def test_reads_the_rendered_page_not_the_plain_fetch(self):
        client = mock.Mock()
        client.render.return_value = PAGE
        html, public = self.read(client)
        self.assertEqual(html, PAGE)
        public.assert_not_called()

    def test_bot_protection_keeps_the_allow_signalorbot_message(self):
        client = mock.Mock()
        client.render.side_effect = SiteAuditBlocked("https://bandra.example/")
        with self.assertRaises(page_enhancer.PageEnhancerError) as ctx:
            self.read(client)
        self.assertEqual(str(ctx.exception), page_enhancer.BLOCKED_MESSAGE)


class BlockedPageTests(SimpleTestCase):
    def test_firewall_block_explains_what_to_do(self):
        response = mock.Mock(status_code=403, content=b"")
        session = mock.Mock()
        session.get.return_value = response
        with (
            mock.patch("apps.analyzer.services.page_enhancer.validate_public_url"),
            mock.patch("apps.analyzer.services.page_enhancer.guarded_session", return_value=session),
            self.assertRaises(page_enhancer.PageEnhancerError) as ctx,
        ):
            page_enhancer._fetch_html("https://bandra.example/")
        self.assertIn("Allow SignalorBot", str(ctx.exception))


class SiteAuditFallbackTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Bandra House", url="https://bandra.example/", owner_email=OWNER
        )
        self.run = AnalysisRun.objects.create(
            organization=self.org, url="https://bandra.example/", email=OWNER, status="complete"
        )
        self.blocked = page_enhancer.PageEnhancerError(page_enhancer.BLOCKED_MESSAGE)

    def read(self, client):
        with (
            mock.patch(f"{SVC}.resolve_store_integration_for_run", return_value=None),
            mock.patch("apps.analyzer.services.page_enhancer._fetch_html", side_effect=self.blocked),
            mock.patch(f"{SVC}.SiteAuditClient.from_settings", return_value=client),
        ):
            return page_section_audit.page_html(self.run, "https://bandra.example/")

    def test_blocked_page_is_read_through_the_site_audit_crawler(self):
        client = mock.Mock()
        client.page_html.return_value = PAGE
        self.assertEqual(self.read(client), PAGE)
        client.page_html.assert_called_once_with("https://bandra.example/")

    def test_keeps_the_blocked_message_when_the_crawler_fails_too(self):
        client = mock.Mock()
        client.page_html.side_effect = SiteAuditError("down")
        with self.assertRaises(page_enhancer.PageEnhancerError) as ctx:
            self.read(client)
        self.assertEqual(str(ctx.exception), page_enhancer.BLOCKED_MESSAGE)

    def test_other_errors_do_not_use_the_crawler(self):
        client = mock.Mock()
        with (
            mock.patch(f"{SVC}.resolve_store_integration_for_run", return_value=None),
            mock.patch(
                "apps.analyzer.services.page_enhancer._fetch_html",
                side_effect=page_enhancer.PageEnhancerError("The page answered with an error (500)."),
            ),
            mock.patch(f"{SVC}.SiteAuditClient.from_settings", return_value=client),
            self.assertRaises(page_enhancer.PageEnhancerError),
        ):
            page_section_audit.page_html(self.run, "https://bandra.example/")
        client.page_html.assert_not_called()


class QuoteSectionTests(SimpleTestCase):
    def test_review_sections_get_no_edits(self):
        from apps.analyzer.services.page_section_audit import _section_result
        from apps.analyzer.services.page_sections import Section

        section = Section(
            index=0,
            heading="What our customers say",
            blocks=[{"index": 0, "tag": "p", "text": "I was totally amazed by the product delivered."}],
        )
        plan = SectionPlan(
            section=0,
            gap="Missing 'personalized gifts'.",
            primary=["personalized gifts"],
            edits=[
                BlockEdit(block=0, new_text="I was totally amazed by the [[p:personalized gifts]] delivered.")
            ],
        )
        result = _section_result(section, plan, {"allowed_paths": set(), "page_text": "", "phrase_uses": {}})
        self.assertEqual(result["edits"], [])


class ScanTraceTests(SectionsApiTests):
    def test_each_scan_is_one_trace_for_the_brand_account(self):
        with (
            mock.patch(f"{SVC}.tracing.start_run") as start,
            mock.patch(f"{SVC}.tracing.end_run") as end,
            mock.patch(f"{SVC}.usage.bind_run") as bind,
            mock.patch(f"{SVC}.usage.unbind") as unbind,
        ):
            res, _ = self.scan(self.plan())
        self.assertEqual(res.status_code, 200)
        kwargs = start.call_args.kwargs
        self.assertEqual(kwargs["user_id"], OWNER)
        self.assertEqual(kwargs["session_id"], f"org-{self.org.id}")
        self.assertEqual(kwargs["tags"], ["page-enhancer"])
        bind.assert_called_once()
        end.assert_called_once()
        unbind.assert_called_once()


class PageFindingsTests(SectionsApiTests):
    def finding(self, run, pages, status="pending", title="Remove keyword stuffing"):
        from apps.analyzer.models import Recommendation, UserAction

        rec = Recommendation.objects.create(
            analysis_run=run,
            pillar="content",
            priority="high",
            title=title,
            description="d",
            action="a",
            category="content",
            affected_pages=pages,
        )
        return UserAction.objects.create(
            user_email=OWNER,
            analysis_run=run,
            recommendation=rec,
            action_type="content",
            title=title,
            description="The phrase is over-repeated.",
            status=status,
        )

    def test_only_open_findings_on_this_page_are_listed(self):
        from apps.analyzer.services.page_findings import page_findings, same_page

        mine = self.finding(self.run, ["https://www.bandra.example/rooms/"])
        self.finding(self.run, ["https://bandra.example/about"], title="Other page")
        self.finding(self.run, ["https://bandra.example/rooms"], status="completed", title="Done")
        self.assertTrue(same_page("http://Bandra.example/rooms?x=1", "https://www.bandra.example/rooms/"))
        found = page_findings(self.run, "https://bandra.example/rooms")
        self.assertEqual([f["action_id"] for f in found], [mine.id])

    def test_saved_audit_returns_findings_and_another_brand_gets_none(self):
        self.finding(self.run, ["https://bandra.example/"])
        res = self.client.get(self.endpoint, {"email": OWNER, "url": "https://bandra.example/"})
        self.assertEqual(res.status_code, 200)
        self.assertEqual([f["title"] for f in res.json()["findings"]], ["Remove keyword stuffing"])
        other = self.client.get(
            self.endpoint, {"email": "stranger@example.test", "url": "https://bandra.example/"}
        )
        self.assertIn(other.status_code, (403, 404))

    def test_the_writer_is_told_about_the_findings(self):
        self.finding(self.run, ["https://bandra.example/"])
        res, ask = self.scan(self.plan())
        self.assertEqual(res.status_code, 200)
        self.assertIn("Remove keyword stuffing", ask.call_args.args[0])
        self.assertEqual(res.json()["audit"]["findings"][0]["title"], "Remove keyword stuffing")


class ActionLinkTests(PageFindingsTests):
    def linked_plan(self, action_id, needs=None):
        from apps.analyzer.services.page_section_audit import NeedsFacts

        plan = self.plan()
        plan.sections[0].fixes = [action_id, 999999]
        plan.needs_facts = needs or []
        return plan

    def test_a_section_names_only_real_actions_it_fixes(self):
        action = self.finding(self.run, ["https://bandra.example/"])
        res, ask = self.scan(self.linked_plan(action.id))
        self.assertIn(f"#{action.id}", ask.call_args.args[0])
        self.assertEqual(res.json()["audit"]["sections"][0]["fixes"], [action.id])
        self.assertTrue(res.json()["audit"]["actions_linked"])

    def test_needs_facts_lists_unfixed_actions_and_drops_fixed_ones(self):
        from apps.analyzer.services.page_section_audit import NeedsFacts

        fixed = self.finding(self.run, ["https://bandra.example/"])
        open_ = self.finding(self.run, ["https://bandra.example/"], title="Add specs")
        needs = [
            NeedsFacts(problem=open_.id, missing="room sizes"),
            NeedsFacts(problem=fixed.id, missing="x"),
        ]
        res, _ = self.scan(self.linked_plan(fixed.id, needs))
        self.assertEqual(
            res.json()["audit"]["needs_facts"], [{"action_id": open_.id, "missing": "room sizes"}]
        )

    def test_actions_with_a_saved_rewrite_are_flagged_in_the_plan(self):
        from apps.analyzer.agent_plan import rewrite_ready_ids

        action = self.finding(self.run, ["https://bandra.example/"])
        self.scan(self.linked_plan(action.id))
        self.assertIn(action.id, rewrite_ready_ids(self.run))

    def test_owner_facts_are_saved_and_given_to_the_writer(self):
        from apps.analyzer.services.page_findings import with_owner_facts

        url = f"/api/analyzer/runs/s/{self.run.slug}/content/sections/facts/"
        res = self.client.post(url, {"email": OWNER, "text": "Rooms are 220 sq ft."}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertIn("Rooms are 220 sq ft.", with_owner_facts(self.org, "facts"))
        empty = self.client.post(url, {"email": OWNER, "text": "  "}, format="json")
        self.assertEqual(empty.status_code, 400)
        stranger = self.client.post(url, {"email": "stranger@example.test", "text": "x"}, format="json")
        self.assertIn(stranger.status_code, (403, 404))
