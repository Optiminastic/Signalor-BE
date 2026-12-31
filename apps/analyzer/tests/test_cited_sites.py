"""The first-visit popup: cited sites split into those we sell and those we can ask for."""

from apps.analyzer.models import AnalysisRun, PromptCitation, PromptResult, PromptTrack

from .test_marketplace import OWNER, _as, _Base


class CitedSitesTests(_Base):
    def _answer(self, prompt, domains, *, engine="chatgpt", named=False, **flags):
        track, _ = PromptTrack.objects.get_or_create(analysis_run=self.run, prompt_text=prompt)
        result = PromptResult.objects.create(
            prompt_track=track, engine=engine, response_text="Text", brand_mentioned=named
        )
        for domain in domains:
            PromptCitation.objects.create(
                prompt_result=result, url=f"https://{domain}/a", domain=domain, **flags
            )

    def get(self):
        with _as(OWNER):
            return self.client.get(f"/api/analyzer/runs/s/{self.run.slug}/backlinks/cited-sites/").json()

    def test_splits_sites_we_sell_from_sites_to_ask_for(self):
        self._answer("best cases", ["techblog.com", "reviews.net"])
        self._answer("best cases", ["reviews.net"], engine="claude")
        self._answer("cheap cases", ["reviews.net"])
        body = self.get()
        self.assertEqual(body["total"], 2)
        self.assertEqual(
            body["available"],
            {"count": 1, "sites": [{"domain": "techblog.com", "prompts": 1, "engines": ["chatgpt"]}]},
        )
        self.assertEqual(
            body["on_request"],
            {
                "count": 1,
                "sites": [{"domain": "reviews.net", "prompts": 2, "engines": ["chatgpt", "claude"]}],
            },
        )
        self.assertEqual([s["domain"] for s in body["top"]], ["reviews.net", "techblog.com"])

    def test_a_competitors_own_site_is_left_out(self):
        self._answer("best cases", ["rival.store"], is_competitor=True)
        self._answer("best cases", ["reviews.net"])
        body = self.get()
        self.assertEqual(body["total"], 1)
        self.assertNotIn("rival.store", str(body))

    def test_shops_are_left_out(self):
        self._answer("best cases", ["amazon.in", "flipkart.com", "reviews.net"])
        body = self.get()
        self.assertEqual((body["total"], body["on_request"]["count"]), (1, 1))
        self.assertNotIn("amazon.in", str(body))

    def test_prompts_that_name_the_brand_dont_count(self):
        self._answer("best cases", ["reviews.net"], named=True)
        body = self.get()
        self.assertEqual((body["total"], body["top"]), (0, []))

    def test_says_when_ai_already_used_the_brands_own_site(self):
        self.assertFalse(self.get()["own_site_cited"])
        self._answer("best cases", ["acme.com"], is_brand=True)
        self.assertTrue(self.get()["own_site_cited"])

    def test_first_analysis_only_until_the_second_one_finishes(self):
        self.assertFalse(self.get()["first_analysis"])  # still running
        AnalysisRun.objects.filter(pk=self.run.pk).update(status=AnalysisRun.Status.COMPLETE)
        self.assertTrue(self.get()["first_analysis"])
        AnalysisRun.objects.create(
            url="https://acme.com", organization=self.org, email=OWNER, status=AnalysisRun.Status.COMPLETE
        )
        self.assertFalse(self.get()["first_analysis"])

    def test_lists_four_and_counts_the_rest(self):
        self._answer("best cases", [f"site{i}.net" for i in range(7)])
        group = self.get()["on_request"]
        self.assertEqual((group["count"], len(group["sites"])), (7, 4))

    def test_a_stranger_gets_404(self):
        with _as("stranger@example.com"):
            url = f"/api/analyzer/runs/s/{self.run.slug}/backlinks/cited-sites/"
            self.assertEqual(self.client.get(url).status_code, 404)
