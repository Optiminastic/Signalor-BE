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
        self.assertEqual(svc.rule_category("old.reddit.com"), "forums")
        self.assertEqual(svc.rule_category("www.quora.com"), "forums")
        self.assertEqual(svc.rule_category("youtube.com"), "social")
        self.assertEqual(svc.rule_category("g2.com"), "marketplaces")
        self.assertEqual(svc.rule_category("github.com"), "docs")
        self.assertEqual(svc.rule_category("maps.google.com"), "docs")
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
        DomainCategory.objects.create(domain="vercel.com", category="vendors", source="model")
        out = svc.domain_analysis(self.run, background=False)
        self.assertEqual((out["domains"][0]["category"], out["pending"]), ("vendors", 0))

    def test_rule_hits_are_cached_for_every_brand(self):
        self.cite("https://medium.com/@a/post")
        svc.domain_analysis(self.run, background=False)
        self.assertEqual(DomainCategory.objects.get(domain="medium.com").source, "rules")


class ModelTests(SimpleTestCase):
    def test_only_allowed_categories_for_asked_domains_are_kept(self):
        reply = (
            '{"vercel.com": "vendors", "smallblog.io": "blogs", "x.io": "brand", "other.com": "news",'
            ' "old.io": "unclassified"}'
        )
        with mock.patch("core.llm.client.ask_llm", return_value=reply):
            labels = svc.classify_with_model(["vercel.com", "smallblog.io", "x.io", "old.io"])
        self.assertEqual(
            labels, {"vercel.com": "vendors", "smallblog.io": "blogs"}
        )  # no brand, no extras, and Unclassified is gone (old.io stays pending)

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


class CompetitorTests(_Base):
    def test_a_tracked_competitors_site_is_a_competitor_for_this_brand_only(self):
        from apps.analyzer.models import Competitor

        Competitor.objects.create(analysis_run=self.run, name="Rival", url="https://www.rival.io")
        Competitor.objects.create(analysis_run=self.run, name="Self", url="https://acme.com")
        self.cite("https://blog.rival.io/post")
        out = svc.domain_analysis(self.run, background=False)
        self.assertEqual(out["domains"][0]["category"], "vendors")
        self.assertFalse(DomainCategory.objects.filter(domain="blog.rival.io").exists())  # not global


class MarketCitationsTests(_Base):
    def test_counts_every_ai_answer_and_the_ones_naming_the_brand(self):
        self.cite("https://www.reddit.com/r/a")
        self.cite("https://www.reddit.com/r/b", named=False)
        self.cite("https://news.example.com/a", deleted=True)  # deleted prompt
        track = PromptTrack.objects.create(analysis_run=self.run, prompt_text="serp")
        serp = PromptResult.objects.create(prompt_track=track, engine="google", brand_mentioned=True)
        PromptCitation.objects.create(
            prompt_result=serp, url="https://g.com/x", domain=""
        )  # not an AI answer
        out = svc.market_citations(self.run, background=False)
        self.assertEqual(
            out["domains"], [{"domain": "reddit.com", "citations": 2, "naming": 1, "category": "forums"}]
        )
        self.assertEqual((out["total"], out["pending"]), (2, 0))


@override_settings(REQUIRE_VERIFIED_IDENTITY=False)
class MarketCitationsApiTests(_Base):
    def call(self, email=OWNER):
        with (
            mock.patch("core.auth.identity.verified_email", return_value=email),
            mock.patch.object(svc, "_classify_in_background"),
        ):
            return self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/cited-domains/")

    def test_endpoint_lists_every_cited_domain(self):
        self.cite("https://www.reddit.com/r/a", named=False)
        res = self.call()
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.json()["domains"][0]["domain"], "reddit.com")

    def test_another_brands_caller_gets_404(self):
        self.assertEqual(self.call(email="x@evil.com").status_code, 404)
