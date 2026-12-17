"""Edit with Agent: the article's chat, the two tools, and keeping or discarding the proposal."""

from unittest import mock

from django.test import SimpleTestCase, override_settings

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


class FlaggedClaimTests(SimpleTestCase):
    def test_a_failed_check_gets_one_clean_up_pass_that_names_the_claims(self):
        from apps.analyzer.services import article_revise
        from apps.analyzer.services.article_revise import Revision

        draft = mock.Mock(
            organization=mock.Mock(),
            title="T",
            meta_description="m",
            markdown="# T\nWe have 100,000 customers.",
            check_issues=["100,000 customers"],
        )
        first = Revision(title="T", meta_description="m", markdown="still 100,000 customers", summary="Done.")
        clean = Revision(title="T", meta_description="m", markdown="clean", summary="x")
        bad = mock.Mock(passed=False, issues=("100,000 customers not in knowledge",))
        good = mock.Mock(passed=True, issues=())
        with (
            mock.patch.object(article_revise, "ContentDraft", side_effect=lambda **kw: mock.Mock(**kw)),
            mock.patch.object(article_revise, "display_name", return_value="Brand"),
            mock.patch.object(article_revise, "brand_card", return_value="card"),
            mock.patch.object(article_revise, "ask_structured", side_effect=[first, clean]) as ask,
            mock.patch.object(article_revise, "fact_check_text", side_effect=[bad, good]),
        ):
            plan, verdict = article_revise._checked_edit(draft, "Mention the brand", "facts")
        self.assertEqual(plan.markdown, "clean")
        self.assertTrue(verdict.passed)
        self.assertIn("100,000 customers", ask.call_args_list[0].args[0])
        self.assertIn("100,000 customers not in knowledge", ask.call_args_list[1].args[0])


class OutOfCreditTests(SimpleTestCase):
    def test_an_out_of_credit_refusal_is_named(self):
        with mock.patch.object(article_revise, "account_problem", return_value=402):
            self.assertIn("out of credit", article_revise._unavailable())
        with mock.patch.object(article_revise, "account_problem", return_value=None):
            self.assertIn("Try again", article_revise._unavailable())

    @override_settings(CACHES={"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}})
    def test_the_client_remembers_an_account_refusal(self):
        from django.core.cache import cache

        from core.llm import client

        cache.delete(client._ACCOUNT_FLAG_KEY)
        self.assertIsNone(client.account_problem())
        client._flag_account_problem(402)
        self.assertEqual(client.account_problem(), 402)
        cache.delete(client._ACCOUNT_FLAG_KEY)
