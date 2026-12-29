"""Onboarding brand profile: sources, grounding, saving, access and prompt grounding.

Run: python manage.py test apps.analyzer.tests.test_onboarding_profile
"""

from datetime import timedelta
from unittest import mock

from bs4 import BeautifulSoup
from django.test import RequestFactory, SimpleTestCase, TestCase
from django.utils import timezone
from rest_framework.parsers import JSONParser
from rest_framework.request import Request
from rest_framework.test import APIClient

from apps.analyzer.pipeline.crawler import CrawlResult, _populate_from_html
from apps.analyzer.pipeline.utils import extract_internal_links
from apps.analyzer.services import onboarding_profile as op
from apps.analyzer.services.page_preview import PreviewError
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
            op.key_pages(links, "https://ltm.com"),
            ["https://ltm.com/about-us/", "https://ltm.com/services", "https://ltm.com/contact"],
        )

    def test_key_pages_mix_kinds_and_keep_one_for_locations(self):
        about = [f"https://www.ltm.com/about-us/{n}" for n in ("partners", "team", "brand", "history")]
        links = [
            "https://www.ltm.com/about-us",
            *about,
            "https://www.ltm.com/contactus",
            "https://www.ltm.com/about-us/global-footprint",
            "https://www.ltm.com/services/cloud",
            "https://www.ltm.com/industries/banking",
        ]
        picked = op.key_pages(links, "https://ltm.com")
        self.assertEqual(
            picked,
            [
                "https://www.ltm.com/about-us",
                "https://www.ltm.com/services/cloud",
                "https://www.ltm.com/industries/banking",
                about[0],
                "https://www.ltm.com/about-us/global-footprint",
            ],
        )

    def test_www_and_bare_address_are_one_site(self):
        html = """<a href="https://www.ltm.com/services/">S</a><a href="/services">S</a>
        <a href="https://careers.ltm.com/jobs">J</a><a href="https://notltm.com/x">X</a>"""
        links = extract_internal_links(BeautifulSoup(html, "html.parser"), "https://ltm.com")
        self.assertEqual(links, ["https://www.ltm.com/services"])

    def test_the_menu_does_not_fill_every_page(self):
        def page(url):
            result = CrawlResult(url=url)
            body = "Offices in India and Poland" if "locations" in url else "We build software"
            menu = "<div>What we do</div><a href='/locations'>Where we are</a>"
            _populate_from_html(result, f"{menu}<p>{body}</p><script>x=1</script><!-- old -->", url)
            return result

        with mock.patch(f"{SVC}._page", side_effect=page):
            pages = op.read_site("https://ltm.com")
        self.assertEqual([p["text"] for p in pages][1:], ["Offices in India and Poland"])

    def test_location_pages_are_read_by_the_browser_first(self):
        with (
            mock.patch(f"{SVC}._browser_page", return_value="browser") as browser,
            mock.patch(f"{SVC}._page", return_value="plain"),
        ):
            self.assertEqual(op._extra_page("https://ltm.com/about-us/global-footprint"), "browser")
            self.assertEqual(op._extra_page("https://ltm.com/services"), "plain")
            browser.return_value = None
            self.assertEqual(op._extra_page("https://ltm.com/locations"), "plain")

    def test_browser_reads_a_site_that_refuses_a_plain_visit(self):
        html = "<title>LTM</title><p>IT services for banks</p>"
        with (
            mock.patch(f"{SVC}._page", return_value=None),
            mock.patch("apps.analyzer.site_audit.client.renderer_configured", return_value=True),
            mock.patch("apps.analyzer.services.page_preview.read_page", return_value=html) as read,
        ):
            pages = op.read_site("https://ltm.com")
            self.assertIn("IT services for banks", pages[0]["text"])
            read.side_effect = PreviewError("blocked")
            self.assertEqual(op.read_site("https://ltm.com"), [])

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

    def test_sources_count_website_pages_and_google_results_apart(self):
        profile, _ = self._draft()
        self.assertEqual((profile.sources["website_pages"], profile.sources["search_results"]), (1, 1))

    def _old_draft(self, **sections):
        """A half-filled draft saved before its checking time was kept."""
        return BrandProfile.objects.create(
            organization=self.org,
            identity={"name": "LTM", "short_description": "My own words."},
            sources={"onboarding": ["https://g.co/1"]},
            **sections,
        )

    def test_reopening_fills_only_the_empty_fields(self):
        self._old_draft(positioning={"category": "Tech services"})
        self.suggested = [{"name": "Wipro", "url": "https://wipro.com"}]
        profile, _ = self._draft()
        profile.refresh_from_db()
        self.assertEqual(profile.identity["short_description"], "My own words.")
        self.assertEqual(profile.positioning["category"], "Tech services")
        self.assertEqual(profile.canonical_facts["products"], ["Cloud migration", "Managed services"])
        self.assertEqual([c["name"] for c in profile.competitors], ["Accenture", "Infosys", "Wipro"])
        self.assertEqual(profile.status, BrandProfile.Status.PENDING)

    def test_own_competitors_stay_when_other_fields_are_filled(self):
        self._old_draft(competitors=[{"name": "Mine", "url": ""}])
        profile, _ = self._draft()
        self.assertEqual([c["name"] for c in profile.competitors], ["Mine"])

    def test_empty_fields_are_tried_once_a_day(self):
        self._old_draft()
        _, ask = self._draft(pages=[], search=[])
        ask.assert_not_called()  # nothing could be read, so there is nothing to ask about
        profile, ask = self._draft()
        ask.assert_not_called()
        self.assertEqual(profile.sources["onboarding"], ["https://g.co/1"])  # a failed try keeps them
        profile.sources["checked_at"] = (timezone.now() - timedelta(hours=25)).isoformat()
        profile.save()
        _, ask = self._draft()
        ask.assert_called_once()

    def test_a_profile_approved_during_the_reading_is_left_alone(self):
        profile = self._old_draft()

        def approve(*_args, **_kwargs):
            BrandProfile.objects.filter(pk=profile.pk).update(status=BrandProfile.Status.APPROVED)
            return DRAFT

        with (
            mock.patch(f"{SVC}.read_site", return_value=SOURCES[:1]),
            mock.patch(f"{SVC}.search_results", return_value=[]),
            mock.patch(f"{SVC}._ask", side_effect=approve),
            mock.patch(f"{SVC}.suggest_competitors", return_value=[]),
        ):
            out = op.draft_profile(self.org, brand="LTM", url="https://ltm.com")
        self.assertEqual(out.status, BrandProfile.Status.APPROVED)
        self.assertEqual(out.canonical_facts, {})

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
