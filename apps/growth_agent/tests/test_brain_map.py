"""
The agent's brain map: every item the owner sees, its status, and the links between them.

No model and no network: the map is built from stored rows and the agent's own tables.

Run: python manage.py test apps.growth_agent.tests.test_brain_map --settings=config.settings.test
"""

from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import override_settings
from django.utils import timezone

from apps.organizations.models import BrandCorpusChunk

from ..models import GrowthProgram
from ..models_memory import AgentMemory
from ..models_runs import AgentRoutine
from ..services.agent import registry
from ..services.agent.results import ToolKind
from ..services.brain import map as brain_map
from ..services.brain import nodes
from ..services.context import snapshot
from ..services.context.areas import AREAS
from ..services.memory import store
from ..services.runs.routines import CATALOGUE, WEEKLY_CONTENT_REVIEW, WEEKLY_DASHBOARD_BRIEF
from .test_api import OTHER_EMAIL, PRO_EMAIL
from .test_execution_flow import ExecutionTestCase

REAL_CACHE = override_settings(
    CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
)
VOICE_NOTE = "Write in British English, with no exclamation marks."
NOTE = "Never mention the competitor Acme in any copy."


@REAL_CACHE
class BrainBase(ExecutionTestCase):
    def setUp(self):
        super().setUp()
        cache.clear()
        self.other_program = GrowthProgram.objects.create(
            organization=self.other_org, created_by_email=OTHER_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        self.base = f"/api/growth/programs/{self.pro_org.slug}/brain/"

    def build(self):
        return brain_map.build(self.program)

    def node(self, node_id, brain=None):
        return next(node for node in (brain or self.build())["nodes"] if node["id"] == node_id)

    def chunk(self, org, url="https://brand.test/pricing", days_old=0):
        row = BrandCorpusChunk.objects.create(
            organization=org, source_url=url, text="Plans start at 20 a month.", content_hash=url[-60:]
        )
        if days_old:
            BrandCorpusChunk.objects.filter(pk=row.pk).update(
                updated_at=timezone.now() - timedelta(days=days_old)
            )
        return row


class ShapeTests(BrainBase):
    def test_every_column_is_on_the_map(self):
        kinds = {node["kind"] for node in self.build()["nodes"]}
        self.assertEqual(kinds, {"job", "skill", "brand", "core", "knowledge", "source"})

    def test_ids_are_unique_and_every_link_joins_two_items(self):
        brain = self.build()
        ids = [node["id"] for node in brain["nodes"]]
        self.assertEqual(len(ids), len(set(ids)))
        for edge in brain["edges"]:
            self.assertIn(edge["from"], ids)
            self.assertIn(edge["to"], ids)

    def test_every_kind_of_tool_has_a_name_and_every_tool_is_listed(self):
        used = {registry.get(name).kind for name in registry.names()}
        self.assertEqual(used - set(nodes.SKILLS), set())
        listed = "\n".join(node["text"] for node in self.build()["nodes"] if node["kind"] == "skill")
        for name in registry.names():
            self.assertIn(f"- {name}:", listed)

    def test_every_dashboard_area_is_an_item_with_its_page(self):
        brain = self.build()
        for area in AREAS:
            node = self.node(nodes.area_id(area.key), brain)
            self.assertEqual(node["title"], area.title)
            self.assertEqual(node["link"]["type"], "page")
        self.assertEqual(self.node(nodes.area_id("visibility"), brain)["link"]["target"], "")


class JobTests(BrainBase):
    def test_a_routine_shows_its_day_goal_and_whether_it_is_on(self):
        brain = self.build()
        review = self.node(nodes.job_id(WEEKLY_CONTENT_REVIEW), brain)
        self.assertEqual(review["status"], nodes.OK)
        self.assertEqual(review["text"], CATALOGUE[WEEKLY_CONTENT_REVIEW].goal)
        self.assertIn({"label": "Day", "value": "Monday"}, review["facts"])
        self.assertIn({"label": "Last review", "value": "Has not run yet"}, review["facts"])
        self.assertEqual(self.node(nodes.job_id(WEEKLY_DASHBOARD_BRIEF), brain)["status"], nodes.OFF)

    def test_a_job_links_only_to_the_tools_its_policy_allows(self):
        AgentRoutine.objects.filter(program=self.program).delete()
        edges = self.build()["edges"]
        targets = lambda job: {edge["to"] for edge in edges if edge["from"] == job}  # noqa: E731
        brief = targets(nodes.job_id(WEEKLY_DASHBOARD_BRIEF))
        self.assertEqual(brief, {nodes.skill_id(ToolKind.READ)})
        review = targets(nodes.job_id(WEEKLY_CONTENT_REVIEW))
        self.assertEqual(review, {nodes.skill_id(ToolKind.READ), nodes.skill_id(ToolKind.PLAN)})
        self.assertIn(nodes.skill_id(ToolKind.MEMORY), targets(nodes.CHAT_JOB))


class CoreTests(BrainBase):
    def test_preferences_show_only_notes_that_are_not_about_the_brand(self):
        self.assertEqual(self.node(nodes.MEMORY)["status"], nodes.EMPTY)
        store.add(self.program, NOTE)
        store.add(self.program, VOICE_NOTE, topic=AgentMemory.Topic.VOICE)
        memory = self.node(nodes.MEMORY)
        self.assertEqual(memory["status"], nodes.OK)
        self.assertEqual(memory["text"], f"- {NOTE}")
        self.assertEqual(memory["size"], {"used": 2, "cap": store.MAX_MEMORIES, "unit": "notes in all"})

    def test_another_brands_notes_never_reach_the_map(self):
        store.add(self.other_program, "The other brand sells only in France.")
        store.suggest(self.other_program, "Stop writing about Paris so much.", "evidence")
        text = str(self.build())
        self.assertNotIn("France", text)
        self.assertNotIn("Paris", text)

    def test_always_loaded_counts_the_brand_the_notes_and_the_snapshot(self):
        before = self.build()["always_loaded"]
        store.add(self.program, NOTE)
        after = self.build()["always_loaded"]
        self.assertGreater(after["used"], before["used"])
        self.assertEqual(after["cap"], before["cap"])
        self.assertLess(after["used"], after["cap"])


class BrandTests(BrainBase):
    def profile(self, *sections):
        return mock.patch.object(nodes, "approved_sections", return_value=list(sections))

    def test_every_part_of_the_brand_is_an_item(self):
        brain = self.build()
        for topic, title, _ in nodes.BRAND_PARTS:
            self.assertEqual(self.node(nodes.brand_id(topic), brain)["title"], title)

    def test_a_part_the_agent_knows_nothing_about_is_flagged(self):
        with self.profile(("Voice", "- Tone: plain and direct")):
            brain = self.build()
        voice = self.node(nodes.brand_id("voice"), brain)
        self.assertEqual(voice["status"], nodes.OK)
        self.assertIn("- Tone: plain and direct", voice["text"])
        audience = self.node(nodes.brand_id("audience"), brain)
        self.assertEqual(audience["status"], nodes.EMPTY)
        self.assertIn("has not learned your audience", audience["status_note"])

    def test_what_the_owner_taught_it_sits_with_the_profile(self):
        store.add(self.program, VOICE_NOTE, topic=AgentMemory.Topic.VOICE)
        with self.profile(("Voice", "- Tone: plain and direct")):
            voice = self.node(nodes.brand_id("voice"))
        self.assertEqual(
            voice["text"],
            f"{nodes.FROM_PROFILE}\n- Tone: plain and direct\n\n{nodes.FROM_OWNER}\n- {VOICE_NOTE}",
        )
        self.assertIn({"label": "Learned from you", "value": "1 note"}, voice["facts"])

    def test_a_note_alone_is_enough_to_know_a_part(self):
        store.add(self.program, VOICE_NOTE, topic=AgentMemory.Topic.VOICE)
        self.assertEqual(self.node(nodes.brand_id("voice"))["status"], nodes.OK)

    def test_a_suggestion_asks_for_review_and_is_never_shown_as_known(self):
        store.suggest(self.program, "Too salesy, drop the exclamation marks.", "evidence")
        memory = self.node(nodes.MEMORY)
        self.assertEqual(memory["status"], nodes.REVIEW)
        self.assertEqual(memory["text"], "")
        self.assertNotIn("salesy", str(self.build()))

    def test_without_an_approved_profile_the_basic_card_is_shown_as_unverified(self):
        with mock.patch.object(nodes, "brand_block", return_value="BRAND CONTEXT (basic): Acme"):
            basic = self.node(nodes.BASIC)
        self.assertEqual(basic["status"], nodes.EMPTY)
        with (
            self.profile(("Voice", "- Tone: plain")),
            mock.patch.object(nodes, "brand_block", return_value="BRAND CONTEXT: Acme"),
        ):
            ids = [node["id"] for node in self.build()["nodes"]]
        self.assertNotIn(nodes.BASIC, ids)

    def test_remembering_and_drafting_link_to_every_part(self):
        edges = self.build()["edges"]
        for topic, _, _ in nodes.BRAND_PARTS:
            for kind in (ToolKind.MEMORY, ToolKind.DRAFT):
                found = [
                    e for e in edges if e["from"] == nodes.skill_id(kind) and e["to"] == nodes.brand_id(topic)
                ]
                self.assertEqual(len(found), 1, (kind, topic))


class KnowledgeTests(BrainBase):
    def summaries(self, **values):
        base = {area.key: {"figure": 1} for area in AREAS}
        return mock.patch.object(snapshot, "summaries", return_value={**base, **values})

    def test_an_area_with_no_data_or_that_failed_is_flagged(self):
        with self.summaries(prompts=snapshot.NO_ANALYSIS, backlinks=snapshot.UNAVAILABLE):
            brain = self.build()
        self.assertEqual(self.node(nodes.area_id("prompts"), brain)["status"], nodes.EMPTY)
        self.assertEqual(self.node(nodes.area_id("backlinks"), brain)["status"], nodes.UNAVAILABLE)
        ok = self.node(nodes.area_id("analytics"), brain)
        self.assertEqual((ok["status"], ok["text"]), (nodes.OK, '{\n  "figure": 1\n}'))

    def test_area_figures_are_kept_for_a_few_minutes(self):
        with self.summaries() as summaries:
            self.build()
            self.build()
        summaries.assert_called_once()

    def test_website_knowledge_counts_only_this_brands_current_pages(self):
        self.assertEqual(self.node(nodes.WEBSITE)["status"], nodes.EMPTY)
        self.chunk(self.pro_org)
        self.chunk(self.pro_org, url="https://brand.test/about")
        self.chunk(self.other_org, url="https://other.test/")
        BrandCorpusChunk.objects.filter(source_url__endswith="/about").update(is_current=False)
        website = self.node(nodes.WEBSITE)
        self.assertEqual(website["status"], nodes.OK)
        self.assertIn({"label": "Pages read", "value": "1"}, website["facts"])

    def test_website_knowledge_goes_stale(self):
        self.chunk(self.pro_org, days_old=nodes.STALE_AFTER_DAYS + 1)
        self.assertEqual(self.node(nodes.WEBSITE)["status"], nodes.STALE)


class SourceTests(BrainBase):
    def test_tools_that_are_not_connected_say_so(self):
        brain = self.build()
        for node_id in (nodes.GMAIL, nodes.BUFFER, nodes.SEARCH_CONSOLE, nodes.PUBLISHING):
            self.assertEqual(self.node(node_id, brain)["status"], nodes.NOT_CONNECTED, node_id)

    def test_a_connected_app_is_an_item_the_chat_can_read(self):
        with mock.patch.object(nodes.connectors, "connected_names", return_value=[("notion", "Notion")]):
            brain = self.build()
        self.assertEqual(self.node("app:notion", brain)["title"], "Notion")
        self.assertIn(
            {"from": nodes.skill_id(ToolKind.APP), "to": "app:notion", "kind": brain_map.READS},
            brain["edges"],
        )


class ApiTests(BrainBase):
    def test_the_owner_reads_the_map(self):
        response = self.signed("GET", self.base, PRO_EMAIL)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.data), {"nodes", "edges", "always_loaded"})

    def test_another_owner_gets_a_404(self):
        self.assertEqual(self.signed("GET", self.base, OTHER_EMAIL).status_code, 404)

    def test_the_map_is_built_in_a_fixed_number_of_queries(self):
        self.build()  # creates the routine rows and warms the caches
        with self.assertNumQueries(FuzzyQueries(most=25)):
            self.build()


class FuzzyQueries(int):
    """An upper bound for assertNumQueries: equal to any count up to ``most``."""

    def __new__(cls, most: int):
        return super().__new__(cls, most)

    def __eq__(self, other):
        return other <= int(self)

    __hash__ = int.__hash__
