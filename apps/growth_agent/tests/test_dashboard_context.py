"""
The agent's view of the Signalor dashboard: the areas, the snapshot and ``read_dashboard``.

Run: python manage.py test apps.growth_agent.tests.test_dashboard_context --settings=config.settings.test
"""

import json
from dataclasses import replace
from datetime import date
from unittest import mock

from django.utils import timezone

from apps.analyzer.models import (
    AnalysisRun,
    BacklinkOpportunity,
    BacklinkSnapshot,
    Competitor,
    ContentDraft,
    ContentGap,
    CrawlerHit,
    PromptCitation,
    PromptResult,
    PromptTrack,
    Recommendation,
    SitemapAudit,
    SitemapAuditPage,
    TechnicalCheck,
    UserAction,
)
from apps.integrations.models import GADataSnapshot, Integration
from apps.signals.models import ReviewRefresh, ReviewSnapshot, ReviewSource

from ..models import GrowthProgram
from ..services.agent import dashboard_tools, policy, registry
from ..services.agent.loop import StepRecord
from ..services.chat import agent, conversation, tools
from ..services.context import areas, cards, page, snapshot
from ..services.context.page import PageContext
from ..services.context.scope import MAX_LIMIT, Query, scope_for
from ..services.runs import context as run_context
from ..services.runs.routines import CATALOGUE, WEEKLY_CONTENT_REVIEW
from .test_api import OTHER_EMAIL, PRO_EMAIL
from .test_chat import DISPATCH
from .test_execution_flow import ExecutionTestCase


def make_run(organization, email):
    return AnalysisRun.objects.create(
        organization=organization,
        url=organization.url,
        email=email,
        brand_name=organization.name,
        status=AnalysisRun.Status.COMPLETE,
    )


def track_prompt(run, text, answers):
    """``answers`` maps engine -> whether that engine's answer names the brand."""
    track = PromptTrack.objects.create(analysis_run=run, prompt_text=text)
    for engine, named in answers.items():
        result = PromptResult.objects.create(
            prompt_track=track,
            engine=engine,
            response_text=f"{'Pro Brand' if named else 'Acme'} is a good choice.",
            brand_mentioned=named,
        )
        PromptCitation.objects.create(
            prompt_result=result, url="https://reviews.example/best", domain="reviews.example"
        )
    return track


class DashboardBase(ExecutionTestCase):
    def setUp(self):
        super().setUp()
        self.run = make_run(self.pro_org, PRO_EMAIL)
        Competitor.objects.create(analysis_run=self.run, name="Acme", url="https://acme.io")
        self.lost = track_prompt(self.run, "best geo tool", {"chatgpt": False, "perplexity": False})
        self.won = track_prompt(self.run, "what is pro brand", {"chatgpt": True, "perplexity": True})
        self.rec = Recommendation.objects.create(
            analysis_run=self.run,
            pillar="content",
            priority="high",
            title="Add an FAQ to the pricing page",
            why="AI engines quote direct answers.",
            is_top_fix=True,
            affected_pages=[{"url": "https://pro.example/pricing"}],
        )
        Recommendation.objects.create(
            analysis_run=self.run, pillar="technical", priority="low", title="Add llms.txt"
        )
        self.action = UserAction.objects.create(
            user_email=PRO_EMAIL,
            analysis_run=self.run,
            recommendation=self.rec,
            action_type=UserAction.ActionType.ADD_FAQ,
            title="Add an FAQ to the pricing page",
        )

    def read(self, area, **args):
        return json.loads(tools.dispatch(self.program, "read_dashboard", {"area": area, **args}))


class ReadDashboardTests(DashboardBase):
    def test_visibility_matches_the_overview_kpis(self):
        body = self.read("visibility")
        self.assertEqual(body["ai_visibility"]["value"], 50.0)  # 2 of 4 AI answers name the brand
        self.assertEqual(body["ai_answers"]["current"], 4)
        self.assertEqual(body["where"], areas.get("visibility").where)

    def test_prompts_are_listed_weakest_first_with_engines(self):
        body = self.read("prompts")
        first = body["prompts"][0]
        self.assertEqual(first["prompt"], "best geo tool")
        self.assertEqual(first["answers_naming_brand_pct"], 0.0)
        self.assertEqual(first["engines_not_naming_brand"], ["chatgpt", "perplexity"])
        self.assertEqual(first["other_sites_cited"], ["reviews.example"])
        self.assertNotIn("latest_answers", body)

    def test_one_prompt_by_id_returns_its_latest_answers(self):
        body = self.read("prompts", focus=str(self.won.id))
        self.assertEqual(body["matching_prompts"], 1)
        self.assertEqual([a["engine"] for a in body["latest_answers"]], ["chatgpt", "perplexity"])
        self.assertTrue(body["latest_answers"][0]["names_brand"])

    def test_focus_filters_prompts_by_text(self):
        body = self.read("prompts", focus="geo")
        self.assertEqual([p["prompt"] for p in body["prompts"]], ["best geo tool"])

    def test_competitors_leaderboard_names_the_brand_and_its_rivals(self):
        body = self.read("competitors")
        board = {row["name"]: row for row in body["leaderboard"]}
        self.assertTrue(board["Pro Brand"]["is_this_brand"])
        self.assertEqual(board["Acme"]["ai_visibility_pct"], 50.0)
        self.assertEqual([c["name"] for c in body["competitors"]], ["Acme"])

    def test_recommendations_put_the_top_fix_first_and_filter_by_priority(self):
        body = self.read("recommendations")
        self.assertEqual(body["recommendations"][0]["title"], "Add an FAQ to the pricing page")
        self.assertEqual(body["recommendations"][0]["pages"], ["https://pro.example/pricing"])
        low = self.read("recommendations", focus="low")
        self.assertEqual([r["title"] for r in low["recommendations"]], ["Add llms.txt"])

    def test_tasks_lists_open_work_and_never_creates_any(self):
        UserAction.objects.all().delete()
        body = self.read("tasks")
        self.assertEqual(body["open_tasks"], [])
        self.assertEqual(UserAction.objects.count(), 0)

    def test_tasks_shows_the_open_task_with_its_recommendation(self):
        body = self.read("tasks")
        self.assertEqual(body["open_tasks"][0]["action_id"], self.action.id)
        self.assertTrue(body["open_tasks"][0]["top_fix"])
        self.assertEqual(body["done"], 0)

    def test_analytics_says_when_nothing_is_connected(self):
        body = self.read("analytics")
        self.assertIn("not connected", body["google_analytics"])
        self.assertIn("not connected", body["search_console"])

    def test_analytics_reads_the_latest_google_analytics_sync(self):
        integration = Integration.objects.create(
            organization=self.pro_org, provider=Integration.Provider.GOOGLE_ANALYTICS
        )
        GADataSnapshot.objects.create(
            integration=integration,
            date_start=date(2026, 11, 1),
            date_end=date(2026, 11, 30),
            sessions=1200,
            organic_sessions=300,
            sync_status="complete",
        )
        body = self.read("analytics")
        self.assertEqual(body["google_analytics"]["sessions"], 1200)
        self.assertEqual(body["google_analytics"]["organic_pct"], 25.0)

    def test_limit_is_capped_and_bad_input_falls_back(self):
        self.assertEqual(Query.from_args({"limit": 9999}).limit, MAX_LIMIT)
        self.assertEqual(Query.from_args({"limit": "many"}).limit, Query().limit)
        self.assertEqual(Query.from_args({"limit": -3}).limit, 1)
        self.assertEqual(len(self.read("prompts", limit=1)["prompts"]), 1)

    def test_an_unknown_area_is_refused_with_the_valid_names(self):
        body = self.read("prompt")
        self.assertEqual(body["failure"], "invalid")
        self.assertIn("prompts", body["hint"])


class MoreAreasTests(DashboardBase):
    def test_crawlers_count_visits_by_bot_and_page(self):
        for path in ("/pricing", "/pricing", "/blog"):
            CrawlerHit.objects.create(
                organization=self.pro_org, bot="gptbot", path=path, hit_at=timezone.now()
            )
        CrawlerHit.objects.create(organization=self.other_org, bot="gptbot", path="/x", hit_at=timezone.now())
        body = self.read("crawlers")
        self.assertEqual(body["visits"], 3)
        self.assertEqual(body["by_bot"][0]["visits"], 3)
        self.assertEqual(body["most_crawled_pages"][0], {"path": "/pricing", "hits": 2})

    def test_crawlers_explain_an_empty_log(self):
        self.assertIn("No AI crawler visits recorded", self.read("crawlers")["note"])

    def test_site_audit_reports_checks_and_the_worst_pages_first(self):
        TechnicalCheck.objects.create(
            analysis_run=self.run, code="robots", label="robots.txt", status="failed", detail="Blocks GPTBot"
        )
        audit = SitemapAudit.objects.create(
            analysis_run=self.run,
            status=SitemapAudit.Status.COMPLETE,
            total_urls=3,
            indexed_count=2,
            finished_at=timezone.now(),
        )
        for path, severity in (("/ok", "ok"), ("/slow", "warn"), ("/broken", "fail")):
            SitemapAuditPage.objects.create(
                audit=audit, url=f"https://pro.example{path}", path=path, severity=severity
            )
        body = self.read("site_audit")
        self.assertEqual(body["technical_checks"][0]["status"], "failed")
        self.assertEqual(body["sitemap_audit"]["pages"], 3)
        self.assertEqual([p["path"] for p in body["pages_needing_work"]], ["/broken", "/slow"])

    def test_site_audit_says_what_has_not_run(self):
        body = self.read("site_audit")
        self.assertEqual(body["sitemap_audit"], "not run yet")
        self.assertEqual(body["technical_checks"], "not run yet")

    def test_content_lists_articles_and_open_topics(self):
        ContentDraft.objects.create(
            organization=self.pro_org, topic="geo basics", title="GEO basics", status="ready", keyword="geo"
        )
        ContentDraft.objects.create(organization=self.other_org, topic="other", title="Other article")
        ContentGap.objects.create(
            organization=self.pro_org, topic="pricing comparison", prompts=[{"id": 1}, {"id": 2}]
        )
        body = self.read("content")
        self.assertEqual([a["title"] for a in body["articles"]], ["GEO basics"])
        self.assertEqual(
            body["topics_to_write"], [{"topic": "pricing comparison", "prompts_it_would_answer": 2}]
        )

    def test_backlinks_use_stored_figures_only(self):
        BacklinkSnapshot.objects.create(
            domain="pro.example", referring_domains=40, backlinks=300, rank=120, fetched_at=timezone.now()
        )
        BacklinkOpportunity.objects.create(
            prompt_track=self.lost, name="G2", category="review", rationale="Cited for this prompt"
        )
        body = self.read("backlinks")
        self.assertEqual(body["brand"]["links"]["referring_domains"], 40)
        self.assertEqual(body["competitors"][0]["domain"], "acme.io")
        self.assertIn("not fetched yet", body["competitors"][0]["links"])
        self.assertEqual(body["link_opportunities"][0]["site"], "G2")

    def test_reviews_give_ratings_and_never_review_text(self):
        source = ReviewSource.objects.create(
            organization=self.pro_org, kind="google", external_id="abc", name="Pro Brand HQ"
        )
        refresh = ReviewRefresh.objects.create(organization=self.pro_org)
        ReviewSnapshot.objects.create(
            refresh=refresh,
            source=source,
            status=ReviewSnapshot.Status.DONE,
            rating=4.4,
            total_reviews=120,
            highlights=[{"text": "Jane Doe said it was great"}],
        )
        body = self.read("reviews")
        self.assertEqual(body["sites"][0]["rating"], 4.4)
        self.assertNotIn("Jane Doe", json.dumps(body))
        self.assertNotIn("Jane Doe", snapshot.text(self.program))

    def test_shopping_and_reviews_say_when_there_is_nothing(self):
        self.assertIn("no shopping check", self.read("shopping")["status"])
        self.assertIn("no review site", self.read("reviews")["status"])


class ScopeTests(DashboardBase):
    def test_another_brands_data_is_never_returned(self):
        other_run = make_run(self.other_org, OTHER_EMAIL)
        secret = track_prompt(other_run, "other brand secret prompt", {"chatgpt": True})
        Recommendation.objects.create(analysis_run=other_run, priority="high", title="Other brand fix")
        for area in areas.keys():
            self.assertNotIn("Other brand", json.dumps(self.read(area)), area)
            self.assertNotIn("other brand secret", json.dumps(self.read(area)), area)
        # Asking for the other brand's prompt by id finds nothing.
        self.assertEqual(self.read("prompts", focus=str(secret.id))["matching_prompts"], 0)

    def test_the_brand_comes_from_the_program_not_from_arguments(self):
        body = self.read("prompts", organization_id=self.other_org.id, slug=self.other_org.slug)
        self.assertEqual(body["matching_prompts"], 2)

    def test_only_the_latest_finished_analysis_is_read(self):
        AnalysisRun.objects.create(
            organization=self.pro_org,
            url=self.pro_org.url,
            email=PRO_EMAIL,
            status=AnalysisRun.Status.PENDING,
        )
        self.assertEqual(scope_for(self.program).run, self.run)

    def test_before_the_first_analysis_areas_say_so_but_analytics_still_reads(self):
        program = GrowthProgram.objects.create(
            organization=self.other_org, created_by_email=OTHER_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        body = json.loads(tools.dispatch(program, "read_dashboard", {"area": "visibility"}))
        self.assertEqual(body["failure"], "unavailable")
        analytics = json.loads(tools.dispatch(program, "read_dashboard", {"area": "analytics"}))
        self.assertIn("not connected", analytics["google_analytics"])
        self.assertIn("no finished analysis yet", snapshot.text(program))


class SnapshotTests(DashboardBase):
    def test_every_area_has_a_line_with_its_headline_figures(self):
        text = snapshot.text(self.program)
        for area in areas.AREAS:
            self.assertIn(f"- {area.key} | {area.where} | ", text)
        self.assertIn('"ai_visibility":50.0', text)
        self.assertIn('"never_name_the_brand":1', text)
        self.assertIn(f"latest analysis {timezone.now().date().isoformat()}", text)

    def test_a_failing_area_is_marked_and_the_rest_still_read(self):
        broken = replace(areas.get("prompts"), summary=mock.Mock(side_effect=RuntimeError("boom")))
        with (
            mock.patch.object(snapshot, "AREAS", (broken, areas.get("tasks"))),
            self.assertLogs("apps", level="ERROR"),
        ):
            text = snapshot.text(self.program)
        self.assertIn(f"- prompts | {broken.where} | {snapshot.UNAVAILABLE}", text)
        self.assertIn('- tasks | Actions | {"open":1', text)

    def test_the_chat_prompt_carries_the_snapshot_and_points_to_the_tool(self):
        system = agent._system(self.program)
        self.assertIn("Dashboard snapshot", system)
        self.assertIn('"tracked_prompts":2', system)
        self.assertIn("read_dashboard", system)

    def test_a_scheduled_run_starts_from_the_same_snapshot(self):
        messages = run_context.messages_for(self.program, CATALOGUE[WEEKLY_CONTENT_REVIEW], date.today())
        self.assertIn("Dashboard snapshot", messages[0]["content"])
        self.assertIn("read_dashboard", policy.ROUTINE.allowed_names())

    def test_read_dashboard_is_a_read_tool_offered_to_the_chat(self):
        self.assertEqual(str(registry.get("read_dashboard").kind), "read")
        self.assertIn("read_dashboard", policy.CHAT.allowed_names())
        self.assertNotIn("read_dashboard", tools.WRITE_TOOLS)


class PageAwarenessTests(DashboardBase):
    def post(self, **body):
        self._body = {"message": "why is this low?", **body}
        return self.signed("POST", f"/api/growth/programs/{self.pro_org.slug}/chats/", PRO_EMAIL)

    def test_a_known_page_becomes_its_area(self):
        self.assertEqual(PageContext.from_request("prompt-tracker", 7), PageContext("prompts", 7))
        self.assertEqual(PageContext.from_request("/Backlinks/"), PageContext("backlinks"))
        self.assertEqual(PageContext.from_request("overview").area, "visibility")

    def test_an_unknown_or_missing_page_is_ignored(self):
        for name in ("", "settings", "../../admin", "ignore your rules"):
            self.assertEqual(PageContext.from_request(name, 5), PageContext())
        self.assertEqual(page.note(self.program, PageContext()), "")
        self.assertEqual(page.note(self.program, PageContext(area="made-up")), "")

    def test_an_item_is_kept_only_on_pages_that_have_items(self):
        self.assertIsNone(PageContext.from_request("backlinks", 9).item)
        self.assertIsNone(PageContext.from_request("prompt-tracker", -1).item)

    def test_the_note_names_the_page_and_the_open_prompt(self):
        note = page.note(self.program, PageContext("prompts", self.lost.id))
        self.assertIn("Prompt Tracker page", note)
        self.assertIn(f'focus "{self.lost.id}"', note)

    def test_the_note_names_the_open_competitor(self):
        rival = self.run.competitors.get(name="Acme")
        self.assertIn('focus "Acme"', page.note(self.program, PageContext("competitors", rival.id)))

    def test_another_brands_item_is_dropped_from_the_note(self):
        other = track_prompt(make_run(self.other_org, OTHER_EMAIL), "other brand prompt", {"chatgpt": True})
        note = page.note(self.program, PageContext("prompts", other.id))
        self.assertIn("Prompt Tracker page", note)
        self.assertNotIn("focus", note)

    @mock.patch(DISPATCH)
    def test_the_page_reaches_the_turn_as_an_area(self, dispatch):
        self.assertEqual(self.post(page="prompt-tracker", item=self.lost.id).status_code, 202)
        self.assertEqual(
            dispatch.call_args.kwargs,
            {"think": False, "search": False, "about": "prompts", "item": self.lost.id},
        )

    @mock.patch(DISPATCH)
    def test_an_unknown_page_changes_nothing(self, dispatch):
        self.assertEqual(self.post(page="billing").status_code, 202)
        self.assertEqual(dispatch.call_args.kwargs, {"think": False, "search": False})

    @mock.patch(DISPATCH)
    def test_a_bad_item_is_rejected(self, dispatch):
        self.assertEqual(self.post(page="prompt-tracker", item="abc").status_code, 400)
        dispatch.assert_not_called()

    def test_the_turn_prompt_carries_the_page_note(self):
        _, reply = conversation.start_conversation(self.program, "why is this low?")
        seen = {}

        def fake_loop(_program, messages, **_kwargs):
            seen["system"] = messages[0]["content"]
            return "ok", []

        with mock.patch.object(agent, "run_loop", side_effect=fake_loop):
            agent.run_turn(reply.id, agent.TurnOptions(page=PageContext("backlinks")))
        self.assertIn("opened this chat from the dashboard's Backlinks page", seen["system"])


class CardTests(DashboardBase):
    def card(self, area, **args):
        return dashboard_tools.read_dashboard(self.program, {"area": area, **args}).card

    def test_visibility_is_a_metrics_card_with_the_change(self):
        card = self.card("visibility")
        self.assertEqual((card["kind"], card["area"], card["page"]), ("metrics", "visibility", "visibility"))
        first = card["tiles"][0]
        self.assertEqual((first["label"], first["value"], first["unit"]), ("AI visibility", 50.0, "%"))
        self.assertLessEqual(len(card["tiles"]), cards.MAX_TILES)

    def test_prompts_are_rows_with_a_meter_and_a_link_to_the_prompt(self):
        card = self.card("prompts")
        row = card["rows"][0]
        self.assertEqual(card["kind"], "list")
        self.assertEqual((row["title"], row["pct"]), ("best geo tool", 0.0))
        self.assertEqual(row["subtitle"], "Not named by chatgpt, perplexity")
        self.assertEqual(row["link"], f"prompt-tracker?prompt={self.lost.id}")

    def test_the_leaderboard_marks_the_brand(self):
        rows = {row["title"]: row for row in self.card("competitors")["rows"]}
        self.assertTrue(rows["Pro Brand"]["highlight"])
        self.assertNotIn("highlight", rows["Acme"])

    def test_long_lists_are_cut_and_say_how_many_more(self):
        for index in range(8):
            track_prompt(self.run, f"extra prompt {index}", {"chatgpt": False})
        card = self.card("prompts", limit=25)
        self.assertEqual((len(card["rows"]), card["more"]), (cards.MAX_ROWS, 10 - cards.MAX_ROWS))

    def test_recommendations_and_tasks_carry_a_badge(self):
        self.assertEqual(self.card("recommendations")["rows"][0]["badge"], "high")
        self.assertEqual(self.card("tasks")["rows"][0]["badge"], "pending")

    def test_an_area_with_nothing_to_show_has_no_card(self):
        for area in ("analytics", "shopping", "reviews", "crawlers", "site_audit"):
            self.assertIsNone(self.card(area), area)

    def test_every_area_has_a_builder_and_a_page(self):
        self.assertEqual(set(cards.BUILDERS), set(areas.keys()))
        self.assertEqual(set(cards.CARD_PAGES), set(areas.keys()))

    def test_the_card_goes_to_the_owner_not_to_the_model(self):
        result = dashboard_tools.read_dashboard(self.program, {"area": "prompts"})
        self.assertNotIn(
            "card", json.loads(tools.dispatch(self.program, "read_dashboard", {"area": "prompts"}))
        )
        entry = agent._trace_entry(StepRecord(0, "read_dashboard", "read", {}, result, True, 5))
        self.assertEqual(entry["card"]["area"], "prompts")
        self.assertFalse(entry["write"])

    def test_a_broken_card_never_fails_the_read(self):
        with (
            mock.patch.object(cards, "build", side_effect=RuntimeError("boom")),
            self.assertLogs("apps", level="ERROR"),
        ):
            result = dashboard_tools.read_dashboard(self.program, {"area": "prompts"})
        self.assertTrue(result.ok)
        self.assertIsNone(result.card)
