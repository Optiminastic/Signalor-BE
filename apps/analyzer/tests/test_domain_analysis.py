"""Domain analysis: cited sites by type for answers that name the brand."""

from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from apps.analyzer.models import AnalysisRun, DomainCategory, PromptCitation, PromptResult, PromptTrack
from apps.analyzer.services import domain_categories as svc
from apps.organizations.models import Organization

OWNER = "o@acme.com"


class RuleTests(SimpleTestCase):
    def test_well_known_sites_and_subdomains(self):
        self.assertEqual(svc.rule_category("en.wikipedia.org"), "encyclopedia")
        self.assertEqual(svc.rule_category("old.reddit.com"), "social")
        self.assertEqual(svc.rule_category("techcrunch.com"), "news")
        self.assertEqual(svc.rule_category("someone.substack.com"), "blogs")
        self.assertEqual(svc.rule_category("cs.stanford.edu"), "education")
        self.assertEqual(svc.rule_category("ox.ac.uk"), "education")
        self.assertIsNone(svc.rule_category("vercel.com"))

    def test_normalize(self):
        self.assertEqual(svc.normalize("https://www.Example.com/a?b=1"), "example.com")
        self.assertEqual(svc.normalize("example.com"), "example.com")


class _Base(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", owner_email=OWNER, url="https://www.acme.com")
        self.run = AnalysisRun.objects.create(url="https://www.acme.com", organization=self.org, email=OWNER)

    def cite(self, url, named=True, deleted=False, is_brand=False):
        track = PromptTrack.objects.create(analysis_run=self.run, prompt_text=f"q {url} {named} {deleted}")
        if deleted:
            PromptTrack.objects.filter(pk=track.pk).update(deleted_at="2026-11-01T00:00:00Z")
        result = PromptResult.objects.create(prompt_track=track, engine="chatgpt", brand_mentioned=named)
        PromptCitation.objects.create(prompt_result=result, url=url, domain="", is_brand=is_brand)


class AnalysisTests(_Base):
    def test_counts_only_answers_that_name_the_brand(self):
        self.cite("https://en.wikipedia.org/wiki/Acme")
        self.cite("https://en.wikipedia.org/wiki/Other")
        self.cite("https://www.reddit.com/r/x", named=False)  # answer didn't name the brand
        self.cite("https://news.example.com/a", deleted=True)  # deleted prompt
        out = svc.domain_analysis(self.run, background=False)
        self.assertEqual(
            out["domains"], [{"domain": "en.wikipedia.org", "citations": 2, "category": "encyclopedia"}]
        )
        self.assertEqual(out["pending"], 0)

    def test_brand_domain_is_brand_and_not_stored_globally(self):
        self.cite("https://acme.com/pricing")
        self.cite("https://docs.acme.com/start")
        out = svc.domain_analysis(self.run, background=False)
        self.assertEqual({d["category"] for d in out["domains"]}, {"brand"})
        self.assertFalse(DomainCategory.objects.filter(category="brand").exists())

    def test_unknown_domains_are_pending_not_guessed_then_cached(self):
        self.cite("https://vercel.com/docs")
        out = svc.domain_analysis(self.run, background=False)
        self.assertEqual((out["domains"][0]["category"], out["pending"]), (None, 1))
        DomainCategory.objects.create(domain="vercel.com", category="unclassified", source="model")
        out = svc.domain_analysis(self.run, background=False)
        self.assertEqual((out["domains"][0]["category"], out["pending"]), ("unclassified", 0))

    def test_rule_hits_are_cached_for_every_brand(self):
        self.cite("https://medium.com/@a/post")
        svc.domain_analysis(self.run, background=False)
        self.assertEqual(DomainCategory.objects.get(domain="medium.com").source, "rules")


class ModelTests(SimpleTestCase):
    def test_only_allowed_categories_for_asked_domains_are_kept(self):
        reply = (
            '{"vercel.com": "unclassified", "smallblog.io": "blogs", "x.io": "brand", "other.com": "news"}'
        )
        with mock.patch("core.llm.client.ask_llm", return_value=reply):
            labels = svc.classify_with_model(["vercel.com", "smallblog.io", "x.io"])
        self.assertEqual(
            labels, {"vercel.com": "unclassified", "smallblog.io": "blogs"}
        )  # no brand, no extras

    def test_model_failure_returns_nothing(self):
        with mock.patch("core.llm.client.ask_llm", return_value="not json"):
            self.assertEqual(svc.classify_with_model(["vercel.com"]), {})


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class ApiTests(_Base):
    def call(self, email=OWNER):
        with (
            mock.patch("core.auth.identity.verified_email", return_value=email),
            mock.patch.object(svc, "_classify_in_background") as bg,
        ):
            return self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/domains/"), bg

    def test_endpoint_returns_domains_and_starts_classifying_unknowns(self):
        self.cite("https://en.wikipedia.org/wiki/Acme")
        self.cite("https://vercel.com/docs")
        res, bg = self.call()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["pending"], 1)
        bg.assert_called_once()

    def test_out_of_scope_caller_gets_404(self):
        res, _bg = self.call(email="x@evil.com")
        self.assertEqual(res.status_code, 404)
