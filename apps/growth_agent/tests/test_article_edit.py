"""Edit with Agent: the article's chat, the two tools, and keeping or discarding the proposal."""

from unittest import mock

from apps.analyzer.models import ContentDraft
from apps.analyzer.services import article_revise

from ..models import AgentConversation, GrowthProgram
from ..services.agent.results import Failure
from ..services.chat import agent, article_tools
from .test_api import PRO_EMAIL, GrowthApiTestCase

REVISION = article_revise.Revision(
    title="New title", meta_description="Short meta", markdown="# New\n\nBody", summary="Shortened it"
)
PASSED = mock.Mock(passed=True, issues=())


class ArticleEditTests(GrowthApiTestCase):
    def setUp(self):
        super().setUp()
        self.program = GrowthProgram.objects.create(
            organization=self.pro_org, created_by_email=PRO_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        self.article = ContentDraft.objects.create(
            organization=self.pro_org,
            topic="Gifts",
            title="Old title",
            markdown="# Old\n\nBody",
            status=ContentDraft.Status.READY,
        )
        self.other = ContentDraft.objects.create(
            organization=self.other_org,
            topic="Theirs",
            title="Theirs",
            markdown="x",
            status=ContentDraft.Status.READY,
        )

    def propose(self, instruction="Shorten it"):
        with (
            mock.patch.object(article_revise, "ask_structured", return_value=REVISION),
            mock.patch.object(article_revise, "fact_check_text", return_value=PASSED),
            mock.patch.object(article_revise, "brand_facts", return_value="facts"),
        ):
            return article_tools.propose_article_edit(
                self.program, {"article_id": self.article.id, "instruction": instruction}
            )

    def test_tools_only_reach_this_brands_articles(self):
        self.assertEqual(
            article_tools.get_article(self.program, {"article_id": self.article.id})["title"], "Old title"
        )
        refused = article_tools.get_article(self.program, {"article_id": self.other.id})
        self.assertEqual(refused.failure, Failure.NOT_FOUND)

    def test_a_proposal_leaves_the_article_until_it_is_kept(self):
        result = self.propose()
        self.assertEqual(result["summary"], "Shortened it")
        self.article.refresh_from_db()
        self.assertEqual(self.article.title, "Old title")
        proposal = article_revise.pending(self.article)
        kept = article_revise.decide(self.article.id, self.pro_org.id, proposal["id"], keep=True)
        self.assertEqual((kept.title, kept.meta_description), ("New title", "Short meta"))
        self.assertIsNone(article_revise.pending(kept))

    def test_only_the_pending_proposal_can_be_kept(self):
        self.propose()
        first = article_revise.pending(ContentDraft.objects.get(pk=self.article.id))["id"]
        self.propose("Again")
        with self.assertRaises(article_revise.ReviseError):
            article_revise.decide(self.article.id, self.pro_org.id, first, keep=True)
        with self.assertRaises(LookupError):
            article_revise.decide(self.article.id, self.other_org.id, first, keep=True)

    def test_a_blank_instruction_is_refused(self):
        self.assertEqual(self.propose("   ").failure, Failure.INVALID)

    def test_the_article_chat_is_reused_and_scoped(self):
        path = f"/api/growth/programs/{self.pro_org.slug}/chats/article/"
        self._body = {"article_id": self.article.id}
        first = self.signed("POST", path, PRO_EMAIL)
        self.assertEqual(first.status_code, 200, first.content)
        again = self.signed("POST", path, PRO_EMAIL)
        self.assertEqual(first.json()["conversation"]["id"], again.json()["conversation"]["id"])
        self._body = {"article_id": self.article.id, "fresh": True}
        self.assertNotEqual(
            self.signed("POST", path, PRO_EMAIL).json()["conversation"]["id"],
            first.json()["conversation"]["id"],
        )
        self._body = {"article_id": self.other.id}
        self.assertEqual(self.signed("POST", path, PRO_EMAIL).status_code, 404)
        conv = AgentConversation.objects.filter(article_id=self.article.id).first()
        self.assertIn(f"article #{self.article.id}", agent._system(self.program, conv))
