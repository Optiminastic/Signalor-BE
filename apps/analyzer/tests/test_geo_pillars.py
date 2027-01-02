"""The ten GEO pillars (services/geo_pillars/): the rules, the measurements and the endpoint."""

from __future__ import annotations

from datetime import date, timedelta
from unittest.mock import Mock, patch

import requests
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.test import APIClient

from apps.analyzer.models import (
    AnalysisRun,
    BacklinkSnapshot,
    GeoPillarScore,
    PromptCitation,
    PromptResult,
    PromptTrack,
)
from apps.analyzer.services.geo_pillars import (
    bots,
    cited,
    engine,
    keyterms,
    markup,
    measures,
    offsite,
    pages,
    prompts,
    runner,
    sitemap,
)
from apps.analyzer.services.geo_pillars.dates import parse_date
from apps.analyzer.services.geo_pillars.engine import Check, Measure
from apps.analyzer.services.page_preview import BLOCKED_MESSAGE
from apps.organizations.models import Organization

HOME = """<html><head><title>Acme Lamps | Handmade lamps</title>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Organization",
"name":"Acme Lamps","url":"https://acme.example","sameAs":["https://www.youtube.com/@acme"]}</script></head>
<body><h1>Lamps</h1><p>%s</p>
<a href="/about">About</a><a href="/contact">Contact</a><a href="/policies/privacy">Privacy</a>
<a href="/cart">Cart</a><a href="/collections/desk?sort=new">Desk sorted</a><a href="/collections/desk">Desk</a>
<a href="/guide.pdf">Guide</a><a href="https://www.instagram.com/acme">Instagram</a>
<a href="https://other.example/x">Other</a><time datetime="2026-12-01">1 Dec</time></body></html>""" % (
    "We make lamps by hand in Pune. " * 60
)


FULL_OFFSITE = offsite.Offsite(
    brand="Acme Lamps",
    sites=40,
    editorial=5,
    panel=True,
    wikidata=True,
    wikipedia=False,
    rating=4.5,
    rating_source="trustpilot.com",
    platforms=dict.fromkeys(offsite.MENTION_SITES, 3),
)


class EngineTests(SimpleTestCase):
    def test_points_add_up_to_100(self):
        self.assertEqual(sum(points for _, points in engine.PILLARS.values()), 100)

    def test_unmeasured_is_left_out_not_zero(self):
        full = Measure([Check("a", 1, 1.0)])
        out = engine.compute({"brand_entity": full, "structured_data": Measure([Check("b", 1, 0.5)])})
        # 15 points at 100 and 10 at 50: the other 75 points are shared, not lost.
        self.assertEqual(out["value"], 80.0)
        self.assertEqual(out["measured_points"], 25)
        semantic = next(p for p in out["pillars"] if p["key"] == "semantic")
        self.assertIsNone(semantic["points"])
        self.assertTrue(semantic["reason"])

    def test_nothing_measured_has_no_score(self):
        self.assertIsNone(engine.compute({})["value"])

    def test_check_that_could_not_be_measured_is_left_out(self):
        self.assertEqual(engine.pillar_score([Check("a", 50, 1.0), Check("b", 50, None)]), 100.0)

    def test_values_are_capped(self):
        self.assertEqual(engine.pillar_score([Check("a", 1, 4.0)]), 100.0)


class PageTests(SimpleTestCase):
    def test_facts(self):
        page = pages.facts("https://acme.example", HOME)
        self.assertTrue(page.ok)
        self.assertEqual(page.schema_names, ["Acme Lamps"])
        self.assertEqual(page.profiles, ["YouTube", "Instagram"])
        self.assertEqual(page.updated, date(2026, 12, 1))

    def test_picks_main_pages_only(self):
        page = pages.facts("https://acme.example", HOME)
        self.assertEqual(
            pages.pick(page),
            [
                "https://acme.example/about",
                "https://acme.example/contact",
                "https://acme.example/collections/desk",
            ],
        )

    def test_lookalike_hosts_are_not_platforms(self):
        self.assertEqual(pages.platforms_in(["https://netflix.com", "https://box.com/x"]), [])
        self.assertEqual(pages.platforms_in(["https://www.tripadvisor.in/x"]), ["Review sites"])

    def test_future_and_broken_dates_are_ignored(self):
        self.assertIsNone(parse_date("2999-01-01"))
        self.assertIsNone(parse_date("soon"))


class MeasureTests(SimpleTestCase):
    def _signals(self, **extra) -> measures.Signals:
        page = pages.facts("https://acme.example", HOME)
        return measures.Signals(brand="Acme Lamps", pages=[page], today=date(2026, 12, 25), **extra)

    def test_unreadable_site_leaves_website_pillars_out(self):
        down = measures.Signals(brand="Acme", pages=[pages.PageFacts(url="https://acme.example", error="No")])
        for key, measure in measures.measure_all(down).items():
            self.assertIsNone(engine.pillar_score(measure.checks), key)
            self.assertTrue(measure.reason, key)

    def test_a_site_that_refuses_us_gets_no_crawlability_score(self):
        shut = pages.PageFacts(url="https://acme.example", error=BLOCKED_MESSAGE)
        for allowed, said in ((None, "couldn't be read either"), (True, "allows 1 of 1 AI bots")):
            row = {"bot": "GPTBot", "engine": "ChatGPT", "access": "unknown", "allowed": allowed}
            found = measures.crawlability(measures.Signals(brand="Acme", pages=[shut], bots=[row]))
            self.assertIsNone(engine.pillar_score(found.checks))
            self.assertIn("blocked our visit", found.reason)
            self.assertIn(said, found.reason)

    def test_unread_robots_is_left_out_of_a_readable_site(self):
        row = {"bot": "GPTBot", "engine": "ChatGPT", "access": "ok", "allowed": None}
        found = measures.crawlability(self._signals(bots=[row], sitemap=True))
        self.assertIsNone(found.checks[0].value)
        self.assertEqual(engine.pillar_score(found.checks), 100.0)

    def test_every_pillar_scores_with_full_signals(self):
        found = self._signals(
            bots=[{"bot": "GPTBot", "engine": "ChatGPT", "access": "ok", "status": 200, "allowed": True}],
            sitemap=True,
            offsite=FULL_OFFSITE,
            authority={"rating": 40, "referring_domains": 120},
            prompt_match=0.5,
            prompt_pages=0.25,
            prompts=4,
            engines_naming=2,
            visibility=30.0,
            citation_share=10.0,
        )
        for key, measure in measures.measure_all(found).items():
            score = engine.pillar_score(measure.checks)
            self.assertIsNotNone(score, key)
            self.assertTrue(0 <= score <= 100, key)

    def test_brand_entity(self):
        checks = {c.label: c.value for c in measures.brand_entity(self._signals()).checks}
        self.assertEqual(checks["Organization markup names your brand"], 1.0)
        self.assertEqual(checks["About page"], 1.0)

    def test_undated_pages_are_not_measured_for_freshness(self):
        page = pages.facts("https://acme.example", HOME.replace('datetime="2026-12-01"', ""))
        found = measures.freshness(measures.Signals(brand="Acme", pages=[page]))
        self.assertIsNone(engine.pillar_score(found.checks))


class BotTests(SimpleTestCase):
    def _check(self, answers: dict[str, tuple[int | None, bool]], robots: str = "") -> dict[str, dict]:
        def visit(_session, _url, agent):
            return next((a for name, a in answers.items() if f"; {name}/" in agent), (200, False))

        with patch.object(bots, "_get", side_effect=visit):
            return {r["bot"]: r for r in bots.check("https://acme.example", robots, pause=0)}

    def test_robots_rule_and_visit_are_separate(self):
        rows = self._check({"GPTBot": (403, False)}, "User-agent: ClaudeBot\nDisallow: /")
        self.assertEqual(rows["GPTBot"]["access"], "blocked")
        self.assertTrue(rows["GPTBot"]["allowed"])
        self.assertFalse(rows["ClaudeBot"]["allowed"])
        self.assertEqual(rows["Google-Extended"]["access"], "rule_only")

    def test_refused_robots_is_unknown_and_a_missing_one_allows_all(self):
        cases = [
            (403, "<html>Attention Required</html>", None),
            (503, "", None),
            (404, "<html>Not found</html>", ""),
            (200, "<!DOCTYPE html><title>Home</title>", ""),
            (200, "<html>Just a moment...</html>", None),
            (200, "User-agent: *", "User-agent: *"),
        ]
        for status, text, want in cases:
            with self.subTest(status=status, text=text), patch.object(bots, "guarded_session") as session:
                session.return_value.get.return_value = Mock(status_code=status, text=text)
                self.assertEqual(bots.read_robots("https://acme.example/x"), want)
        with patch.object(bots, "guarded_session") as session:
            session.return_value.get.side_effect = requests.Timeout
            self.assertIsNone(bots.read_robots("https://acme.example"))
        with patch.object(bots, "_get", return_value=(403, False)):
            rows = bots.check("https://acme.example", None, pause=0)
        self.assertEqual({r["allowed"] for r in rows}, {None})

    def test_stops_when_asked_to_slow_down(self):
        rows = self._check({"GPTBot": (429, False)})
        self.assertEqual({r["access"] for r in rows.values()}, {"unknown", "rule_only"})

    def test_site_that_refuses_browsers_too_is_unknown(self):
        with patch.object(bots, "_get", return_value=(403, False)):
            rows = bots.check("https://acme.example", "", pause=0)
        self.assertNotIn("blocked", {r["access"] for r in rows})

    def test_a_bot_let_in_counts_even_when_our_browser_visit_is_refused(self):
        def visit(_session, _url, agent):
            return (200, False) if "GPTBot" in agent else (403, False)

        with patch.object(bots, "_get", side_effect=visit):
            rows = {r["bot"]: r["access"] for r in bots.check("https://acme.example", "", pause=0)}
        self.assertEqual((rows["GPTBot"], rows["ClaudeBot"]), ("ok", "unknown"))

    def test_the_site_audit_fills_in_only_what_we_could_not_check(self):
        rows = [
            {"bot": "GPTBot", "access": "unknown", "status": None, "allowed": None},
            {"bot": "ClaudeBot", "access": "unknown", "status": None, "allowed": None},
            {"bot": "PerplexityBot", "access": "ok", "status": 200, "allowed": True},
            {"bot": "Amazonbot", "access": "unknown", "status": None, "allowed": None},
        ]
        geo = {
            "bots": [
                {"bot": "GPTBot", "status": 200, "blocked": False, "challenge": False},
                {"bot": "ClaudeBot", "status": 403, "blocked": True, "challenge": False},
                {"bot": "PerplexityBot", "status": 403, "blocked": True, "challenge": False},
            ],
            "robots": {"found": True, "bots_allowed": ["GPTBot"], "bots_blocked": ["ClaudeBot"]},
        }
        found = [(r["access"], r["allowed"]) for r in bots.with_site_audit(rows, geo)]
        self.assertEqual(found, [("ok", True), ("blocked", False), ("ok", True), ("unknown", None)])
        self.assertEqual(bots.with_site_audit(rows, None), rows)


class RunnerTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(
            name="Acme Lamps", owner_email="owner@acme.example", url="https://acme.example"
        )
        self.run_ = AnalysisRun.objects.create(
            url="https://acme.example",
            organization=self.org,
            email="owner@acme.example",
            brand_name="Acme Lamps",
            status=AnalysisRun.Status.COMPLETE,
        )
        self.url = reverse("analyzer:geo-pillars", args=[self.run_.slug])

    def _score(self, **kwargs):
        home = [pages.facts("https://acme.example", HOME)]
        with (
            patch.object(runner, "read_site", return_value=home) as read,
            patch.object(runner.bots, "check", return_value=[]),
            patch.object(runner.bots, "read_robots", return_value=""),
            patch.object(runner, "fetch_file_content", return_value=""),
            patch.object(runner, "read_sitemap", return_value={}),
            patch.object(runner, "authority", return_value=None),  # never the paid lookup
            patch.object(runner, "collect", return_value=FULL_OFFSITE) as self.lookup,
        ):
            return runner.score_run(self.run_.pk, **kwargs), read

    def test_saves_once_per_run(self):
        score, _ = self._score()
        self.assertIsNotNone(score.value)
        self.assertEqual(len(score.pillars), 10)
        _, read = self._score()
        read.assert_not_called()  # a redelivered job costs nothing
        self.assertEqual(GeoPillarScore.objects.count(), 1)

    def test_outside_lookups_are_reused_for_a_month(self):
        self._score()
        self.run_ = AnalysisRun.objects.create(
            url="https://www.acme.example/", organization=self.org, brand_name="Acme Lamps"
        )
        score, _ = self._score()
        self.lookup.assert_not_called()
        self.assertEqual(score.offsite["sites"], 40)
        GeoPillarScore.objects.update(offsite_at=timezone.now() - timedelta(days=31))
        self._score(force=True)
        self.lookup.assert_called_once()

    def test_a_failed_lookup_is_tried_again(self):
        with patch.dict(FULL_OFFSITE.platforms, {"Reddit": None}):
            score, _ = self._score()
        self.assertIsNone(score.offsite_at)

    @override_settings(DEBUG=True, DATAFORSEO_DEMO=True)
    def test_demo_backlinks_never_score(self):
        BacklinkSnapshot.objects.create(domain="acme.example", rank=500, referring_domains=9, backlinks=9)
        self.assertIsNone(runner.authority("https://acme.example"))

    @override_settings(DATAFORSEO_DEMO=False)
    def test_recent_backlinks_are_reused(self):
        BacklinkSnapshot.objects.create(domain="acme.example", rank=500, referring_domains=9, backlinks=9)
        with patch("apps.integrations.services.dataforseo.fetch_domain_metrics") as paid:
            self.assertEqual(
                runner.authority("https://www.acme.example/x"), {"rating": 50, "referring_domains": 9}
            )
        paid.assert_not_called()

    def test_prompt_coverage(self):
        home = [pages.facts("https://acme.example", HOME)]
        listed = ["https://acme.example/blog/desk-lamps-india"]
        fits = prompts.PromptFits(
            fits=[{"prompt": 1, "fit": "fully", "page": 2}, {"prompt": 2, "fit": "none", "page": 1}]
        )
        asked = ["best desk lamps india", "b"]
        with patch.object(prompts, "ask_structured", return_value=fits):
            found = prompts.coverage(asked, home, listed)
            # The homepage (page 1) is never a prompt's own page.
            self.assertEqual((found.match, found.own_page), (0.5, 0.5))
            self.assertIsNone(prompts.coverage([*asked, "c", "d", "e"], home, listed).match)  # cut-off reply
        with patch.object(prompts, "ask_structured", return_value=None):
            self.assertIsNone(prompts.coverage(asked, home, listed).match)

    def test_endpoint_lists_every_pillar_before_measuring(self):
        data = APIClient().get(self.url).json()
        self.assertEqual(len(data["pillars"]), 10)
        self.assertIsNone(data["value"])

    def test_endpoint_returns_the_saved_score(self):
        score, _ = self._score()
        data = APIClient().get(self.url).json()
        self.assertEqual((data["status"], data["value"]), ("ready", score.value))
        self.assertEqual(data["pages_read"], 1)
        self.assertEqual(data["mentions"]["pages"], [])
        self.assertIn({"place": "Reddit", "count": 0}, data["mentions"]["places"])
        # A score from before pages were kept says "not looked up", not "no mentions".
        GeoPillarScore.objects.update(offsite={"sites": 4})
        self.assertIsNone(APIClient().get(self.url).json()["mentions"])

    def test_an_unread_site_shows_no_total_and_the_site_audits_bots(self):
        self._score()
        blocked = {"bot": "GPTBot", "engine": "ChatGPT", "access": "unknown", "status": 403, "allowed": None}
        GeoPillarScore.objects.update(
            value=43, pages=[{"url": self.run_.url, "loads": False}], bots=[blocked], llms_txt=None
        )
        visit = {"bot": "GPTBot", "status": 200, "blocked": False, "challenge": False}
        self.run_.site_audit = {"details": {"geo": {"bots": [visit], "llms_txt": {"found": True}}}}
        self.run_.save(update_fields=["site_audit"])
        data = APIClient().get(self.url).json()
        self.assertIsNone(data["value"])
        self.assertEqual(data["pages_read"], 0)  # a page that refused us was not scanned
        self.assertEqual((data["bots"][0]["access"], data["llms_txt"]), ("ok", True))

    def test_an_unread_sites_brand_is_known_by_its_prompts(self):
        home = [pages.PageFacts(url="https://zerodha.com", error="blocked")]
        about = "Zerodha review: is this stock broker safe?"
        asked = ["Which stock broker has the lowest fees?"]
        self.assertTrue(runner._outside_brand("https://zerodha.com", "Zerodha", home, asked).names(about))
        self.assertFalse(runner._outside_brand("https://zerodha.com", "Zerodha", home, []).names(about))

    def test_other_accounts_get_404(self):
        with patch("core.auth.identity.verified_email", return_value="stranger@else.example"):
            self.assertEqual(APIClient().get(self.url).status_code, 404)

    @override_settings(GEO_PILLARS_ENABLED=True)
    def test_kickoff_queues_the_job(self):
        with patch("core.queue.is_eager", return_value=False), patch("core.queue.send") as send:
            runner.kickoff(self.run_.pk)
        send.assert_called_once_with("analyzer.score_geo_pillars", self.run_.pk)


ACME = offsite.Brand("Acme Lamps", "acme.example", profiles=("https://www.youtube.com/@acme",))
ONE_WORD = offsite.Brand("Bright", "bright.example", context=frozenset({"lamps", "lighting"}))


class BrandNameTests(SimpleTestCase):
    def test_names_only_what_is_clearly_the_brand(self):
        self.assertTrue(ACME.names("Is Acme Lamps any good?"))
        self.assertFalse(ACME.names("Lamps from an acme factory"))
        self.assertFalse(ONE_WORD.names("A bright idea for your kitchen"))
        self.assertTrue(ONE_WORD.names("Bright makes good desk lamps"))
        self.assertTrue(ONE_WORD.names("see bright.example"))

    def test_owns_its_site_and_profiles(self):
        for url in ("https://shop.acme.example/x", "https://m.youtube.com/@acme/videos"):
            self.assertTrue(ACME.owns(url), url)
        self.assertFalse(ACME.owns("https://youtube.com/@acmefan"))
        self.assertFalse(ACME.owns("https://notacme.example"))


@override_settings(DEBUG=False, DATAFORSEO_LOGIN="x", DATAFORSEO_PASSWORD="y")
class OffsiteTests(SimpleTestCase):
    def _mentions(self, items: list[dict], total: int):
        body = {"tasks": [{"result": [{"total_count": total, "items": items}]}]}
        with patch("apps.integrations.services.dataforseo.post_live", return_value=body):
            return offsite.web_mentions(ACME)

    def _item(self, domain: str, title: str, kind: str = "news") -> dict:
        return {
            "url": f"https://{domain}/a",
            "main_domain": domain,
            "page_types": [kind],
            "domain_rank": 300,
            "content_info": {"title": title, "snippet": None},
        }

    def test_web_mentions_leave_out_namesakes_and_the_own_site(self):
        items = [
            self._item("news.example", "Acme Lamps opens a store"),
            self._item("shop.example", "Acme Lamps deals", "ecommerce"),
            self._item("other.example", "Acme anvils"),
            self._item("else.example", "Lamps"),
            self._item("acme.example", "Acme Lamps"),
        ]
        # 2 of the 4 other sites are about the brand, so half of the 100 found count.
        sites, editorial, found = self._mentions(items, 100)
        self.assertEqual((sites, editorial), (50, 1))
        self.assertEqual(
            [(p["site"], p["place"]) for p in found],
            [("news.example", "News and blogs"), ("shop.example", "Other websites")],
        )
        self.assertEqual(self._mentions([], 0), (0, 0, []))

    def test_pages_by_others_are_listed_once(self):
        def result(link: str, title: str) -> dict:
            return {"link": link, "title": title, "snippet": "About Acme Lamps"}

        rows = [
            result("https://www.reddit.com/r/lamps/1", "Acme Lamps any good?"),
            result("https://reddit.com/r/lamps/1/?ref=x", "Acme Lamps any good?"),
            result("https://www.trustpilot.com/review/acme", "Acme Lamps reviews"),
            result("https://acme.example/about", "About us"),
            result("https://www.google.com/goto?url=abc", "Acme Lamps wins"),
            {
                **result("https://www.google.com/goto?url=def", "Lamp makers"),
                "displayedLink": "https://news.example \u203a lamps",
            },
        ]
        entry = {
            "claims": {"P856": [{"mainsnak": {"datavalue": {"value": "https://acme.example/"}}}]},
            "sitelinks": {
                "dewiki": {"title": "Acme", "url": "https://de.wikipedia.org/wiki/Acme"},
                "enwiki": {"title": "Acme Lamps", "url": "https://en.wikipedia.org/wiki/Acme_Lamps"},
            },
        }
        replies = [{"search": [{"id": "Q1"}]}, {"entities": {"Q1": entry}}]
        with patch.object(offsite, "_wikidata", side_effect=replies):
            on_wikidata, article, wiki = offsite.wikidata(ACME)
        self.assertTrue(on_wikidata and article)
        found = offsite.mentions.merge(offsite._pages(rows, ACME), wiki)
        self.assertEqual(
            [(p["place"], p["site"]) for p in found],
            [
                ("Wikipedia", "en.wikipedia.org"),
                ("Wikidata", "wikidata.org"),
                ("Review sites", "trustpilot.com"),
                ("Other websites", "news.example"),
                ("Reddit", "reddit.com"),
            ],
        )

    def test_social_pages_are_found_by_the_sites_address(self):
        hidden = "https://www.google.com/goto?url="
        rows = [
            {"link": hidden + "a", "title": "Acme Lamps (@acme)", "snippet": "acme.example"},
            {"link": hidden + "b", "title": "Acme Lamps review", "snippet": "from acme.example"},
            {"link": hidden + "c", "title": "Another Acme", "snippet": "anvils"},
        ]
        with patch.object(offsite.serper, "search", return_value={"organic": rows}) as asked:
            found = offsite.linked_from(ACME, "Instagram")
            self.assertEqual(offsite.linked_from(ACME), [])  # no site is named, so nothing to list
        self.assertIn("site:instagram.com", asked.call_args_list[0].args[0])
        self.assertEqual(
            [(p["site"], p["place"], p["own"]) for p in found],
            [("instagram.com", "Instagram", True), ("instagram.com", "Instagram", False)],
        )
        self.assertEqual(len(offsite.mentions.merge(found, found)), 2)

    def test_copied_shop_spam_is_not_listed(self):
        spam = {**self._item("copy.example", "Acme Lamps deals"), "domain_rank": 12}
        self.assertEqual(self._mentions([spam], 1), (1, 1, []))

    def test_a_place_without_the_brand_is_zero_and_an_unchecked_one_unknown(self):
        found = {p["place"]: p["count"] for p in offsite.mentions.places([], {"Reddit": True})}
        self.assertEqual((found["Reddit"], found["Quora"]), (0, None))

    def test_failed_lookup_is_unknown(self):
        with patch("apps.integrations.services.dataforseo.post_live", side_effect=RuntimeError("402")):
            self.assertIsNone(offsite.web_mentions(ACME))
        with patch.object(offsite.serper, "search", return_value=None):
            self.assertIsNone(offsite.platform_results("Reddit", ACME))
            self.assertIsNone(offsite.knowledge_panel(ACME))

    def test_own_videos_do_not_count(self):
        def video(channel: str, source: str = "YouTube") -> dict:
            return {"title": "Acme Lamps review", "snippet": "", "source": source, "channel": channel}

        found = [video("Lamp Fan"), video("Acme Lamps India"), video(""), video("Lamp Fan", "Facebook")]
        with patch.object(offsite.serper, "videos", return_value={"videos": found}):
            self.assertEqual(offsite.platform_results("YouTube", ACME)[0], 1)
        with patch.object(offsite.serper, "videos", return_value=None):
            self.assertIsNone(offsite.platform_results("YouTube", ACME))

    def test_hidden_addresses_count_and_staff_lists_do_not(self):
        hidden = "https://www.google.com/goto?url=abc"
        rows = [
            {"link": hidden, "title": "Acme Lamps wins an award", "snippet": ""},
            {"link": hidden, "title": "Acme Lamps", "snippet": "their own page"},
            {"link": hidden, "title": '40+ "Jane" profiles', "snippet": "Acme Lamps, +3 more"},
            {"link": "https://in.linkedin.com/in/jane", "title": "Jane", "snippet": "Works at Acme Lamps"},
        ]
        with patch.object(offsite.serper, "search", return_value={"organic": rows}):
            self.assertEqual(offsite.platform_results("LinkedIn", ACME)[0], 1)

    def test_rating_with_most_reviews_wins(self):
        rows = [
            {"link": "https://www.trustpilot.com/review/acme", "rating": 2.1, "ratingCount": 9},
            {
                "link": "https://judge.me/reviews/stores/acme",
                "snippet": "Customers gave Acme Lamps 5.0 out of 5 stars based on 802 reviews.",
            },
        ]
        self.assertEqual(offsite._review_rating(rows), (5.0, "judge.me"))
        self.assertEqual(offsite._review_rating(rows[:1]), (2.1, "trustpilot.com"))
        self.assertIsNone(offsite._review_rating([{"link": "x", "snippet": "5 reasons"}]))

    def test_written_name(self):
        for name, stated, expected in (
            ("Theprintstore", "The Print Store India", "The Print Store India"),
            ("Zerodha", "Zerodha Broking Limited", "Zerodha"),
            ("AcmeLamps", "Acme Lamps Pvt. Ltd.", "Acme Lamps"),
            ("Acme Lamps", "Acme Lamps India", "Acme Lamps"),
        ):
            self.assertEqual(offsite.written_name(name, [stated]), expected)

    def test_copied_spam_pages_count_once(self):
        copy = "Buy from Acme Lamps with free delivery"
        items = [self._item(f"copy{n}.example", copy, "ecommerce") for n in range(4)]
        found = self._mentions([*items, self._item("news.example", "Acme Lamps opens")], 5)
        self.assertEqual(found[:2], (2, 1))

    def test_hidden_addresses_do_not_count_when_google_dropped_the_site_limit(self):
        rows = [
            {"link": "https://www.google.com/goto?url=abc", "title": "Contact Acme Lamps", "snippet": ""},
            {"link": "https://acme.example/", "title": "Acme Lamps", "snippet": ""},
        ]
        with patch.object(offsite.serper, "search", return_value={"organic": rows}):
            self.assertEqual(offsite.platform_results("Review sites", ACME), (0, []))

    def test_only_the_brands_own_panel_counts(self):
        def panel(website: str, first: str) -> tuple:
            data = {
                "knowledgeGraph": {"title": "Acme Lamps", "website": website, "rating": 4.9},
                "organic": [{"link": first, "title": "Acme Lamps"}],
            }
            with patch.object(offsite.serper, "search", return_value=data):
                return offsite.knowledge_panel(ACME)[:2]

        own, other = "https://www.acme.example", "https://acme-lamps.other"
        self.assertEqual(panel(other, own), (False, None))
        self.assertEqual(panel(own, other), (True, 4.9))
        self.assertEqual(panel("", own), (True, 4.9))
        self.assertEqual(panel("", other), (False, None))


class KeyTermTests(SimpleTestCase):
    SHOWN = """<h1>Moon lamp</h1><p>A soft glowing lamp printed by hand from plant based plastic, made to
    order in Pune.</p><b>&#8377;499</b> Acme Lamps"""

    def _missing(self, raw: str) -> list[str]:
        return keyterms.missing_terms(
            keyterms.key_terms("Acme Lamps", "Moon lamp", self.SHOWN, ["pune"]), raw
        )

    def test_same_page_hides_nothing(self):
        self.assertEqual(self._missing(self.SHOWN), [])

    def test_price_added_by_javascript_is_missing(self):
        raw = self.SHOWN.replace("<b>&#8377;499</b>", "<script>price = '499'</script>")
        self.assertEqual(self._missing(raw), ["price"])

    def test_empty_shell_hides_everything(self):
        self.assertEqual(
            self._missing("<div id=root></div>"),
            ["brand name", "main heading", "price", "description", "prompt words"],
        )

    def test_crawl_check_names_what_is_hidden(self):
        page = pages.PageFacts(url="https://acme.example", hidden=["price"])
        check = measures._without_javascript(measures.Signals(brand="Acme", pages=[page]))
        self.assertEqual(check.value, 0)
        self.assertIn("price", check.detail)
        self.assertIn("price", page.row()["issues"][-1])


class MarkupTests(SimpleTestCase):
    def test_page_kinds(self):
        for path, kind in (
            ("", "home"),
            ("/products/moon-lamp", "product"),
            ("/collections/lamps", "listing"),
            ("/blog/how-to", "article"),
            ("/pages/faqs", "faq"),
            ("/pages/about-us", "about"),
            ("/random", "other"),
        ):
            self.assertEqual(markup.page_kind(f"https://acme.example{path}"), kind, path)

    def test_fit_and_truth(self):
        self.assertTrue(markup.fits("product", ["ProductGroup"]))
        self.assertFalse(markup.fits("product", ["Organization"]))
        self.assertIsNone(markup.fits("other", []))
        product = [{"@type": "Product", "name": "Moon lamp", "offers": {"price": "1499.00"}}]
        self.assertEqual(markup.matches_page(product, "Moon Lamp Rs. 1,499"), 1.0)
        self.assertEqual(markup.matches_page(product, "Moon Lamp Rs. 1,299"), 0.5)
        self.assertIsNone(markup.matches_page([{"@type": "Organization", "name": "Acme"}], "Acme"))


class SitemapTests(SimpleTestCase):
    def _read(self, files: dict[str, bytes]) -> dict:
        class Reply:
            def __init__(self, body: bytes | None):
                self.status_code = 200 if body else 404
                self.raw = type("Raw", (), {"read": staticmethod(lambda *_a, **_k: body)})

            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

        with patch.object(sitemap, "guarded_session") as session:
            session.return_value.get.side_effect = lambda url, **_kw: Reply(files.get(url))
            return sitemap.read_sitemap("https://acme.example", "")

    def test_follows_an_index_and_reads_dates(self):
        ns = b'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9"'
        found = self._read(
            {
                "https://acme.example/sitemap.xml": b"<sitemapindex %s><sitemap>"
                b"<loc>https://acme.example/s1.xml</loc></sitemap></sitemapindex>" % ns,
                "https://acme.example/s1.xml": b"<urlset %s><url><loc>https://acme.example/a</loc>"
                b"<lastmod>2026-01-02T10:00:00Z</lastmod></url></urlset>" % ns,
            }
        )
        self.assertEqual(found, {"https://acme.example/a": date(2026, 1, 2)})

    def test_missing_or_broken_sitemap_is_empty(self):
        self.assertEqual(self._read({}), {})
        self.assertEqual(self._read({"https://acme.example/sitemap.xml": b"<html><p>"}), {})


class CitedPagesTests(TestCase):
    TEXT = "The best gift lamps this year, compared by our editors. " * 20

    def test_verdict(self):
        def page(body: str) -> str:
            return f"<title>Best lamps</title><body>{body}</body>"

        self.assertEqual(cited.verdict(page(self.TEXT), ACME), cited.MISSING)
        self.assertEqual(cited.verdict(page(self.TEXT + "Acme Lamps"), ACME), cited.MENTIONS)
        link = '<a href="https://www.acme.example/desk">this one</a>'
        self.assertEqual(cited.verdict(page(self.TEXT + link), ACME), cited.MENTIONS)
        # A challenge page or an empty shell says nothing about the brand.
        self.assertEqual(cited.verdict(page("Just a moment..."), ACME), cited.UNKNOWN)
        longer = offsite.Brand("Acme Lamps India", "acme.example")
        self.assertEqual(cited.verdict(page(self.TEXT + "Acme Lamps"), longer, "Acmelamps"), cited.UNKNOWN)

    def test_lists_only_pages_that_leave_the_brand_out(self):
        run = AnalysisRun.objects.create(url="https://acme.example", brand_name="Acme Lamps")
        run.competitors.create(name="Glowbug", url="https://glowbug.example")
        track = PromptTrack.objects.create(analysis_run=run, prompt_text="best lamps")
        links = {
            "https://guide.example/best?utm_source=openai": {},
            "https://names.example/acme": {},
            "https://closed.example/": {},
            "https://glowbug.example/": {"is_competitor": True},
            "https://acme.example/": {"is_brand": True},
        }
        for engine_name in ("chatgpt", "claude"):
            answer = PromptResult.objects.create(
                prompt_track=track, engine=engine_name, response_text="Try these."
            )
            for url, flags in links.items():
                PromptCitation.objects.create(
                    prompt_result=answer, url=url, domain=pages.host(url), position=1, **flags
                )

        # A coarse clock can stamp the answers at the very end of the window, which is left out.
        earlier = timezone.now() - timedelta(hours=1)
        PromptResult.objects.filter(prompt_track=track).update(checked_at=earlier)

        def fetch(url: str) -> str:
            if "closed" in url:
                raise cited.page_preview.PreviewError("blocked")
            return f"<body>{self.TEXT} Glowbug {'Acme Lamps' if 'names' in url else ''}</body>"

        with patch.object(cited.page_preview, "fetch_html", side_effect=fetch):
            found = cited.check(run, ACME)
        self.assertEqual([found[k] for k in ("total", "opened", "mentions", "unknown")], [3, 3, 1, 1])
        self.assertEqual(len(found["pages"]), 1)
        row = found["pages"][0]
        self.assertEqual((row["url"], row["answers"]), ("https://guide.example/best", 2))
        self.assertEqual((row["engines"], row["names"]), (["chatgpt", "claude"], ["Glowbug"]))
        self.assertNotIn("quotes", row)
        named = {p["url"]: p for p in found["naming"]}
        self.assertEqual(len(named), 2)
        both = named["https://names.example/acme"]
        self.assertTrue(both["you"])
        self.assertIn("Acme Lamps", both["quotes"][cited.YOU])
        self.assertIn("Glowbug", both["quotes"]["Glowbug"])
