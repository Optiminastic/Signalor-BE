"""Request backlink: who can ask, for which sites, and how often."""

from datetime import timedelta
from unittest.mock import patch

from django.utils import timezone

from apps.analyzer.models import BacklinkRequest, DomainCategory, PromptCitation, PromptResult, PromptTrack
from apps.analyzer.services import backlink_requests
from apps.analyzer.services.citation_gaps import report_for_run

from .test_marketplace import OWNER, _as, _Base


class _Requests(_Base):
    def setUp(self):
        super().setUp()
        patcher = patch("apps.analyzer.services.domain_categories._classify_in_background")
        patcher.start()
        self.addCleanup(patcher.stop)

    def cite(self, *domains, **flags):
        track, _ = PromptTrack.objects.get_or_create(analysis_run=self.run, prompt_text="best cases")
        result = PromptResult.objects.create(prompt_track=track, engine="chatgpt", response_text="Text")
        for domain in domains:
            PromptCitation.objects.create(
                prompt_result=result, url=f"https://{domain}/a", domain=domain, **flags
            )

    def api(self, method, path="", body=None, who=OWNER):
        url = f"/api/analyzer/runs/s/{self.run.slug}/backlinks/requests/{path}"
        with _as(who):
            return getattr(self.client, method)(url, body, content_type="application/json")

    def ask(self, domain, who=OWNER):
        return self.api("post", body={"domain": domain}, who=who)

    def gap(self, domain):
        targets = report_for_run(self.run, verify=False)["targets"]
        return next(t for t in targets if t["domain"] == domain)


class AskTests(_Requests):
    def test_a_request_is_saved_and_shown_on_the_gap(self):
        self.cite("reviews.net")
        self.assertTrue(self.gap("reviews.net")["can_request"])
        res = self.ask("www.Reviews.net")
        self.assertEqual(res.status_code, 201)
        self.assertEqual(
            res.json(), {"domain": "reviews.net", "request": "new", "requests": {"limit": 5, "used": 1}}
        )
        row = BacklinkRequest.objects.get()
        self.assertEqual((row.requested_by, row.prompts), (OWNER, 1))
        gap = self.gap("reviews.net")
        self.assertEqual((gap["request"], gap["can_request"]), ("new", False))

    def test_asking_twice_uses_one_request(self):
        self.cite("reviews.net")
        self.ask("reviews.net")
        self.assertEqual(self.ask("reviews.net").json()["requests"]["used"], 1)

    def test_five_a_month_then_it_starts_again(self):
        sites = [f"site{i}.net" for i in range(6)]
        self.cite(*sites)
        for site in sites[:5]:
            self.assertEqual(self.ask(site).status_code, 201)
        refused = self.ask(sites[5])
        self.assertEqual(refused.status_code, 400)
        self.assertIn("all 5 requests", refused.json()["detail"])
        BacklinkRequest.objects.update(created_at=timezone.now() - timedelta(days=32))
        self.assertEqual(self.ask(sites[5]).status_code, 201)

    def test_shops_competitors_and_sites_we_sell_cant_be_requested(self):
        self.cite("amazon.in", "techblog.com")
        self.cite("rival.store", is_competitor=True)
        for domain in ("amazon.in", "techblog.com", "rival.store", "never-cited.com", None, 5):
            self.assertEqual(self.ask(domain).status_code, 400, domain)
        for domain in ("amazon.in", "techblog.com", "rival.store"):
            self.assertFalse(self.gap(domain)["can_request"], domain)
        self.assertFalse(BacklinkRequest.objects.exists())

    def test_only_kinds_of_site_we_can_get_are_offered(self):
        for domain, kind in (("slack.com", "vendors"), ("nicheblog.net", "blogs"), ("tradenews.net", "news")):
            DomainCategory.objects.create(domain=domain, category=kind, source="model")
        yes = ("nicheblog.net", "tradenews.net", "forbes.com", "reddit.com", "quora.com", "medium.com",
               "substack.com", "linkedin.com", "in.linkedin.com", "unknown.net")  # fmt: skip
        no = ("slack.com", "g2.com", "crunchbase.com", "gartner.com", "docs.aws.amazon.com")
        for domain in yes + no:
            self.cite(domain)
        self.assertEqual(backlink_requests.askable(list(yes + no)), set(yes))
        for domain in no:
            self.assertFalse(self.gap(domain)["can_request"], domain)
            self.assertEqual(self.ask(domain).status_code, 400, domain)
        self.assertEqual(self.ask("reddit.com").status_code, 201)

    def test_a_request_made_before_the_type_was_known_stays(self):
        self.cite("slack.com")
        self.ask("slack.com")
        DomainCategory.objects.create(domain="slack.com", category="vendors", source="model")
        self.assertEqual(self.gap("slack.com")["request"], "new")

    def test_only_a_signed_in_member_can_ask(self):
        self.cite("reviews.net")
        self.assertEqual(self.ask("reviews.net", who="stranger@example.com").status_code, 404)
        url = f"/api/analyzer/runs/s/{self.run.slug}/backlinks/requests/"
        anon = self.client.post(url, {"domain": "reviews.net"}, content_type="application/json")
        self.assertIn(anon.status_code, (401, 403))
        self.assertFalse(BacklinkRequest.objects.exists())


class CancelTests(_Requests):
    def test_a_new_request_can_be_taken_back_and_stops_counting(self):
        self.cite("reviews.net")
        self.ask("reviews.net")
        self.assertEqual(self.api("delete", "reviews.net/").json()["requests"]["used"], 0)
        self.assertTrue(self.gap("reviews.net")["can_request"])

    def test_not_once_staff_have_started(self):
        self.cite("reviews.net")
        self.ask("reviews.net")
        BacklinkRequest.objects.update(status="working")
        self.assertEqual(self.api("delete", "reviews.net/").status_code, 409)
        self.assertEqual(self.api("delete", "reviews.net/", who="stranger@example.com").status_code, 404)
        self.assertTrue(BacklinkRequest.objects.exists())
