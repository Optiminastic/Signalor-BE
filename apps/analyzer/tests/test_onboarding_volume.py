"""Google searches beside onboarding prompts: market, fallbacks, cost control and access."""

from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from rest_framework.test import APIClient

from apps.analyzer.services import onboarding_volume as ov
from apps.analyzer.tests.test_onboarding_profile import OWNER, _as
from apps.integrations.services.dataforseo import DataForSEOError, fetch_search_volume
from apps.organizations.models import BrandProfile, Organization

SVC = "apps.analyzer.services.onboarding_volume"
LONG = "Which AI consulting firms help large US banks modernise old systems without downtime?"
MEMORY = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}


@override_settings(CACHES=MEMORY)
class PromptVolumeTests(TestCase):
    def setUp(self):
        cache.clear()
        self.org = Organization.objects.create(name="LTM", owner_email=OWNER, url="https://ltm.com")

    def _market(self, name):
        BrandProfile.objects.create(
            organization=self.org,
            status=BrandProfile.Status.APPROVED,
            audience={"target_markets": [name]},
        )

    def _run(self, prompts, volumes, topics=None):
        kwargs = {"side_effect": volumes} if isinstance(volumes, Exception) else {"return_value": volumes}
        with (
            mock.patch(f"{SVC}.topic_terms", return_value=topics or {}),
            mock.patch(f"{SVC}.fetch_search_volume", **kwargs) as fetch,
        ):
            return ov.prompt_volumes(self.org, prompts), fetch

    def test_a_long_prompt_shows_its_topic_in_the_brands_country(self):
        self._market("India")
        out, fetch = self._run(
            [LONG],
            {"ai consulting": 5400, "consulting": 90000},
            {LONG: ["ai consulting for banks", "ai consulting", "consulting"]},
        )
        self.assertEqual(out["market"], "India")
        self.assertEqual(out["volumes"], [{"prompt": LONG, "volume": 5400, "keyword": "ai consulting"}])
        self.assertEqual(fetch.call_args.kwargs["location_code"], 2356)

    def test_a_short_prompt_uses_its_own_searches_without_symbols(self):
        prompt = "Best CRM, for startups?"
        out, fetch = self._run([prompt], {"best crm for startups": 900, "crm": 50}, {prompt: ["crm"]})
        self.assertEqual(out["volumes"][0]["volume"], 900)
        self.assertEqual(fetch.call_args.args[0], {"best crm for startups", "crm"})

    def test_a_region_or_no_market_is_worldwide(self):
        self._market("Europe")
        out, fetch = self._run(["best crm"], {"best crm": 10})
        self.assertEqual(out["market"], "Worldwide")
        self.assertIsNone(fetch.call_args.kwargs["location_code"])

    def test_no_searches_is_zero_but_a_failed_lookup_is_unknown(self):
        out, _ = self._run(["best crm"], {}, {"best crm": ["crm"]})
        self.assertEqual(out["volumes"][0]["volume"], 0)
        out, _ = self._run(["other tool"], DataForSEOError("402"), {"other tool": ["tool"]})
        self.assertIsNone(out["volumes"][0]["volume"])
        # A failure isn't kept: the next try asks again.
        out, _ = self._run(["other tool"], {"other tool": 70})
        self.assertEqual(out["volumes"][0]["volume"], 70)

    def test_only_a_new_prompt_is_paid_for(self):
        self._run(["best crm"], {"best crm": 10})
        out, fetch = self._run(["best crm", "best erp"], {"best erp": 20})
        self.assertEqual(fetch.call_args.args[0], {"best erp"})
        self.assertEqual([v["volume"] for v in out["volumes"]], [10, 20])
        _, fetch = self._run(["best erp"], {})
        fetch.assert_not_called()

    def test_topic_terms_are_cleaned_and_a_failed_model_gives_none(self):
        topics = [ov._Topic(index=0, terms=["CRM, software", "", "crm"]), ov._Topic(index=9, terms=["x"])]
        with mock.patch(f"{SVC}.ask_structured", return_value=ov._Topics(topics=topics)):
            self.assertEqual(ov.topic_terms([LONG]), {LONG: ["crm software", "crm"]})
        with mock.patch(f"{SVC}.ask_structured", return_value=None):
            self.assertEqual(ov.topic_terms([LONG]), {})

    def test_a_skipped_prompt_is_asked_again(self):
        first = ov._Topics(topics=[ov._Topic(index=0, terms=["crm"])])
        second = ov._Topics(topics=[ov._Topic(index=0, terms=["erp"])])
        with mock.patch(f"{SVC}.ask_structured", side_effect=[first, second]):
            self.assertEqual(ov.topic_terms(["a b", "c d"]), {"a b": ["crm"], "c d": ["erp"]})

    def test_the_list_is_capped_and_cleaned(self):
        out, _ = self._run([None, " ", 5, *[f"tool {i}" for i in range(40)]], {})
        self.assertEqual(len(out["volumes"]), ov.MAX_PROMPTS)

    def test_worldwide_sends_no_place(self):
        with mock.patch("apps.integrations.services.dataforseo._post", return_value={}) as post:
            fetch_search_volume(["best crm"], location_code=None)
        self.assertEqual(post.call_args.args[1], [{"keywords": ["best crm"]}])


class EndpointTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="LTM", owner_email=OWNER, url="https://ltm.com")

    def _post(self, email, prompts):
        body = {"org_id": self.org.id, "prompts": prompts}
        with _as(email), mock.patch("apps.analyzer.views.onboarding_profile.prompt_volumes") as volumes:
            volumes.return_value = {"market": "India", "volumes": []}
            return APIClient().post("/api/analyzer/onboarding/prompt-volume/", body, format="json"), volumes

    def test_owner_gets_volumes(self):
        resp, volumes = self._post(OWNER, ["best crm"])
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(volumes.call_args.args, (self.org, ["best crm"]))

    def test_a_bad_list_is_empty(self):
        _, volumes = self._post(OWNER, "best crm")
        self.assertEqual(volumes.call_args.args[1], [])

    def test_another_account_gets_404_and_costs_nothing(self):
        resp, volumes = self._post("someone@else.example", ["best crm"])
        self.assertEqual(resp.status_code, 404)
        volumes.assert_not_called()
