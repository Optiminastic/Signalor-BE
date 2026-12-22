"""Onboarding brand profile: sources, grounding, saving, access and prompt grounding.

Run: python manage.py test apps.analyzer.tests.test_onboarding_profile
"""

from unittest import mock

from django.test import RequestFactory, SimpleTestCase, TestCase
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.test import APIClient

from apps.analyzer.services import onboarding_profile as op
from apps.analyzer.views.prompts import _approved_profile_context
from apps.organizations.models import BrandProfile, Organization

OWNER = "owner@ltm.com"
OTHER = "other@evil.com"
SVC = "apps.analyzer.services.onboarding_profile"
SOURCES = [
    {"url": "https://ltm.com", "text": "LTM delivers IT services. Unlike Accenture, we focus on banks."},
    {"url": "https://g.co/1", "text": "LTM vs Infosys: compare IT consulting firms."},
]
DRAFT = op.DraftProfile(
    identity=op._Identity(short_description="LTM is an IT services company.", industry="IT services"),
    positioning=op._Positioning(category="IT services and consulting"),
    products=["Cloud migration", " ", "Managed services"],
    competitors=[
        op._Competitor(name="Accenture", url="accenture.com"),
        op._Competitor(name="Infosys"),
        op._Competitor(name="Made Up Corp"),
        op._Competitor(name="LTM Digital", url="https://www.ltm.com"),
    ],
)


def _as(email):
    from core.auth.jwt import VerifiedUser

    return mock.patch(
        "rest_framework.request.Request.user",
        new_callable=lambda: property(lambda _self: VerifiedUser(email=email)),
    )


class SourceTests(SimpleTestCase):
    def test_key_pages_prefer_about_and_services_on_the_same_site(self):
        links = [
            "https://ltm.com/blog/2024/a-post",
            "https://ltm.com/services",
            "https://other.com/about",
            "https://ltm.com/about-us/",
            "https://ltm.com/contact",
        ]
        self.assertEqual(
            op.key_pages(links, "https://ltm.com"), ["https://ltm.com/about-us/", "https://ltm.com/services"]
        )

    def test_only_competitors_named_in_the_sources_and_not_the_brand(self):
        names = [c["name"] for c in op.grounded_competitors(DRAFT, SOURCES, "https://ltm.com")]
        self.assertEqual(names, ["Accenture", "Infosys"])
        self.assertEqual(
            op.grounded_competitors(DRAFT, SOURCES, "https://ltm.com")[0]["url"], "https://accenture.com"
        )


class DraftTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="LTM", owner_email=OWNER, url="https://ltm.com")
        self.suggested = []

    def _draft(self, draft=DRAFT, pages=SOURCES[:1], search=SOURCES[1:]):
        with (
            mock.patch(f"{SVC}.read_site", return_value=pages),
            mock.patch(f"{SVC}.search_results", return_value=search),
            mock.patch(f"{SVC}._ask", return_value=draft) as ask,
            mock.patch(f"{SVC}.suggest_competitors", return_value=self.suggested),
        ):
            return op.draft_profile(self.org, brand="LTM", url="https://ltm.com"), ask

    def test_saves_a_pending_profile_from_the_sources(self):
        profile, _ = self._draft()
        self.assertEqual(profile.status, BrandProfile.Status.PENDING)
        self.assertEqual(profile.identity["name"], "LTM")
        self.assertEqual(profile.identity["url"], "https://ltm.com")
        self.assertEqual(profile.canonical_facts["products"], ["Cloud migration", "Managed services"])
        self.assertEqual(profile.sources["onboarding"], ["https://ltm.com", "https://g.co/1"])

    def test_suggested_competitors_top_up_the_grounded_ones(self):
        self.suggested = [
            {"name": "Infosys", "url": "https://infosys.com"},
            {"name": "Wipro", "url": "https://wipro.com"},
        ]
        profile, _ = self._draft()
        self.assertEqual([c["name"] for c in profile.competitors], ["Accenture", "Infosys", "Wipro"])

    def test_never_overwrites_an_approved_profile(self):
        BrandProfile.objects.create(
            organization=self.org, status=BrandProfile.Status.APPROVED, identity={"name": "Mine"}
        )
        profile, ask = self._draft()
        self.assertEqual(profile.identity["name"], "Mine")
        ask.assert_not_called()

    def test_reopening_the_step_reuses_the_saved_draft(self):
        first, _ = self._draft()
        again, ask = self._draft()
        self.assertEqual(again.pk, first.pk)
        ask.assert_not_called()

    def test_nothing_readable_or_a_failed_model_leaves_an_empty_profile_to_fill(self):
        for kwargs in ({"pages": [], "search": []}, {"draft": None}):
            BrandProfile.objects.all().delete()
            profile, _ = self._draft(**kwargs)
            self.assertEqual(profile.confidence, 0.0)
            self.assertEqual(profile.identity["name"], "LTM")
            self.assertEqual(profile.identity["short_description"], "")
            self.assertEqual(profile.competitors, [])


class EndpointTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="LTM", owner_email=OWNER, url="https://ltm.com")

    def _post(self, email):
        with (
            _as(email),
            mock.patch(f"{SVC}.read_site", return_value=SOURCES[:1]),
            mock.patch(f"{SVC}.search_results", return_value=[]),
            mock.patch(f"{SVC}._ask", return_value=DRAFT),
            mock.patch(f"{SVC}.suggest_competitors", return_value=[]),
        ):
            return APIClient().post(
                "/api/analyzer/onboarding/brand-profile/", {"org_id": self.org.id}, format="json"
            )

    def test_owner_gets_the_draft(self):
        res = self._post(OWNER)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["slug"], self.org.slug)
        self.assertEqual(res.data["profile"]["positioning"]["category"], "IT services and consulting")

    def test_another_account_gets_404_and_nothing_is_saved(self):
        self.assertEqual(self._post(OTHER).status_code, 404)
        self.assertFalse(BrandProfile.objects.exists())


class CompetitorsEndpointTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="LTM", owner_email=OWNER, url="https://ltm.com")

    def _post(self, email):
        rows = [{"name": "Rival", "url": "https://rival.com"}]
        with _as(email), mock.patch(VIEW_SUGGEST, return_value=rows) as suggest:
            body = {"org_id": self.org.id, "market": "United States"}
            resp = APIClient().post("/api/analyzer/onboarding/competitors/", body, format="json")
        return resp, suggest

    def test_owner_gets_competitors_for_the_market(self):
        resp, suggest = self._post(OWNER)
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["competitors"][0]["name"], "Rival")
        self.assertEqual(suggest.call_args.kwargs["market"], "United States")

    def test_another_account_gets_404(self):
        resp, suggest = self._post("someone@else.example")
        self.assertEqual(resp.status_code, 404)
        suggest.assert_not_called()


VIEW_SUGGEST = "apps.analyzer.views.onboarding_profile.suggest_competitors"


class PromptGroundingTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="LTM", owner_email=OWNER, url="https://ltm.com")

    def _context(self, email, status):
        BrandProfile.objects.update_or_create(
            organization=self.org,
            defaults={
                "status": status,
                "identity": {"name": "LTM"},
                "positioning": {"category": "IT services"},
                "canonical_facts": {"products": ["Cloud migration"]},
            },
        )
        raw = RequestFactory().post("/x", {"org_id": self.org.id}, content_type="application/json")
        request = Request(raw, parsers=[JSONParser()])
        with _as(email):
            return _approved_profile_context(request)

    def test_approved_profile_grounds_the_prompts(self):
        ctx = self._context(OWNER, BrandProfile.Status.APPROVED)
        self.assertEqual(ctx["industry"], "IT services")
        self.assertEqual(ctx["products"], ["Cloud migration"])
        self.assertIn("LTM", ctx["brand_card"])

    def test_unreviewed_or_other_accounts_profiles_are_not_used(self):
        self.assertEqual(self._context(OWNER, BrandProfile.Status.PENDING), {})
        self.assertEqual(self._context(OTHER, BrandProfile.Status.APPROVED), {})


class SuggestTests(SimpleTestCase):
    def test_suggestions_for_a_market_skip_the_brand_and_repeats(self):
        out = op._Suggested(
            competitors=[
                op._Competitor(name="Rival", url="rival.com"),
                op._Competitor(name="rival", url="rival.com"),
                op._Competitor(name="LTM", url="https://www.ltm.com"),
            ]
        )
        with mock.patch("core.llm.structured.ask_structured", return_value=out) as ask:
            rows = op.suggest_competitors("LTM", "https://ltm.com", market="United States")
        self.assertEqual(rows, [{"name": "Rival", "url": "https://rival.com"}])
        self.assertIn("United States", ask.call_args.args[0])

    def test_a_failed_model_suggests_nothing(self):
        with mock.patch("core.llm.structured.ask_structured", return_value=None):
            self.assertEqual(op.suggest_competitors("LTM", "https://ltm.com"), [])
