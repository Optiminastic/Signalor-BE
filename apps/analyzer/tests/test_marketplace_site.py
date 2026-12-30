"""Marketplace filters with counts, and one site's page: details, AI evidence, similar sites."""

from apps.analyzer.models import Competitor, PromptCitation, PromptResult, PromptTrack

from .test_marketplace import OWNER, _as, _Base, _product


class _Catalogue(_Base):
    def setUp(self):
        super().setUp()
        self._details(self.cheap, country="IN", rating=72, spam_score=3, link_rel="sponsored")
        self._details(self.other, country="", rating=55, spam_score=10)
        self.unknown = _product(
            self.vendor_a, "looks.net", cents=200_000, da=60, niches=["Fashion", "Beauty"]
        )
        self._details(self.unknown, country="BR", rating=30, spam_score=None)

    def _details(self, product, *, country, rating, **extras):
        product.country, product.domain_rank, product.extras = country, rating, extras
        product.save()

    def _cite(self, prompt, text, *, named=False, url="https://techblog.com/best", domain="www.techblog.com"):
        track, _ = PromptTrack.objects.get_or_create(analysis_run=self.run, prompt_text=prompt)
        result = PromptResult.objects.create(
            prompt_track=track, engine="chatgpt", response_text=text, brand_mentioned=named
        )
        for _ in range(2):  # cited twice in one answer still counts as one answer
            PromptCitation.objects.create(prompt_result=result, url=url, domain=domain)
        return track

    def browse(self, **params):
        with _as(OWNER):
            return self.client.get(self.url(), params).json()

    def site(self, domain):
        with _as(OWNER):
            return self.client.get(self.url(f"sites/{domain}/"))


class FilterTests(_Catalogue):
    def domains(self, **params):
        return {r["domain"] for r in self.browse(**params)["results"]}

    def test_rows_carry_rating_spam_country_and_the_real_link_tag(self):
        rows = {r["domain"]: r for r in self.browse()["results"]}
        row = rows["techblog.com"]
        self.assertEqual((row["domain_rating"], row["spam_score"], row["country"]), (72, 3, "IN"))
        self.assertEqual(row["link_rel_label"], "Sponsored")
        self.assertIsNone(rows["looks.net"]["spam_score"])
        self.assertEqual(rows["news.io"]["link_rel_label"], "Follow")

    def test_three_percent_counts_as_low_spam_and_unknown_is_its_own_choice(self):
        self.assertEqual(self.domains(spam="low"), {"techblog.com"})
        self.assertEqual(self.domains(spam="high"), {"news.io"})
        self.assertEqual(self.domains(spam="low,unknown"), {"techblog.com", "looks.net"})

    def test_choices_in_a_group_add_up_and_groups_narrow(self):
        self.assertEqual(self.domains(country="IN,BR"), {"techblog.com", "looks.net"})
        self.assertEqual(self.domains(country="none"), {"news.io"})
        self.assertEqual(self.domains(country="IN,BR", niche="beauty"), {"looks.net"})

    def test_counts_ignore_their_own_group_but_follow_the_others(self):
        facets = self.browse(country="IN")["facets"]
        self.assertEqual({c["value"]: c["count"] for c in facets["country"]}, {"IN": 1, "BR": 1, "none": 1})
        self.assertEqual({c["value"]: c["count"] for c in facets["spam"]}, {"low": 1})
        self.assertEqual(facets["niche"], [{"value": "fashion", "label": "Fashion", "count": 1}])

    def test_only_sites_ai_cites(self):
        self._cite("best cases", "Try these.")
        body = self.browse(cited="1")
        self.assertEqual([r["domain"] for r in body["results"]], ["techblog.com"])
        self.assertEqual(body["facets"]["cited"], 1)


class SitePageTests(_Catalogue):
    def test_shows_which_prompts_ai_used_the_site_for_and_who_it_named(self):
        Competitor.objects.create(analysis_run=self.run, name="Motorbae", url="https://motorbae.store")
        self._cite("best cases", "Motorbae is popular.")
        self._cite("best cases", "Try Acme or Motorbae.", named=True)
        self._cite("cheap cases", "No brand here.")
        body = self.site("techblog.com").json()
        proof = body["evidence"]
        self.assertEqual((proof["answers"], proof["prompts_total"], proof["named_you"]), (3, 2, 1))
        first = proof["prompts"][0]
        self.assertEqual((first["prompt"], first["answers"], first["named_you"]), ("best cases", 2, 1))
        self.assertEqual(first["rivals"], ["Motorbae"])
        self.assertEqual(proof["pages"], ["https://techblog.com/best"])
        self.assertTrue(body["site"]["ai_cited"])

    def test_a_site_ai_never_used_says_so(self):
        body = self.site("news.io").json()
        self.assertEqual(body["evidence"]["answers"], 0)
        self.assertEqual(body["evidence"]["prompts"], [])
        self.assertFalse(body["site"]["ai_cited"])

    def test_unsafe_page_addresses_are_left_out(self):
        self._cite("best cases", "Text", url="javascript:alert(1)")
        self.assertEqual(self.site("techblog.com").json()["evidence"]["pages"], [])

    def test_deleted_prompts_dont_count(self):
        from django.utils import timezone

        track = self._cite("best cases", "Text")
        track.deleted_at = timezone.now()
        track.save()
        self.assertEqual(self.site("techblog.com").json()["evidence"]["answers"], 0)

    def test_similar_sites_share_a_niche_and_never_include_the_site_itself(self):
        self.assertEqual([s["domain"] for s in self.site("techblog.com").json()["similar"]], ["looks.net"])
        self.assertEqual(self.site("news.io").json()["similar"], [])

    def test_never_names_the_vendor_or_the_cost(self):
        text = self.site("techblog.com").content.decode()
        self.assertNotIn("Vendor", text)
        self.assertNotIn("wholesale", text)
        self.assertNotIn("provider", text)

    def test_a_site_we_dont_sell_is_404(self):
        self.assertEqual(self.site("nobody.com").status_code, 404)
        self.assertEqual(self.site("unpriced.com").status_code, 404)

    def test_a_stranger_gets_404(self):
        with _as("stranger@example.com"):
            self.assertEqual(self.client.get(self.url("sites/techblog.com/")).status_code, 404)
