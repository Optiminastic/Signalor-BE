"""The inventory match on citation gaps. The model is mocked; no network.

Run: python manage.py test apps.analyzer.tests.test_gap_match --settings=config.settings.test
"""

from collections import Counter
from unittest.mock import patch

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase

from apps.analyzer.models import AnalysisRun, DomainTopic
from apps.analyzer.services import gap_match
from apps.analyzer.services.citation_gaps import CitationGap


def _row(domain, niches, *, da=40, spam=1):
    return {"domain": domain, "niches": niches, "authority": da, "spam_score": spam}


def _gap(domain, **extra):
    return CitationGap(domain=domain, prompts_won=1, citations=1, **extra)


class ParseTopicsTests(SimpleTestCase):
    def test_keeps_known_topics_for_the_domains_asked_about(self):
        text = 'Sure: {"a.com": ["health", "Food", "Travel"], "b.com": ["Wizardry"], "x.com": ["AI"]}'
        self.assertEqual(
            gap_match.parse_topics(text, ["a.com", "b.com", "c.com"]),
            {"a.com": ["Health", "Food"], "b.com": []},
        )

    def test_a_broken_reply_labels_nothing(self):
        for text in ("", None, "no idea", '{"a.com": ["AI"'):
            self.assertEqual(gap_match.parse_topics(text, ["a.com"]), {})


class PickSimilarTests(SimpleTestCase):
    def test_the_first_topic_in_stock_wins_and_picks_are_spread(self):
        one, two = _row("one.com", ["Health"]), _row("two.com", ["Health"])
        shelf, used = {"health": [one, two]}, Counter()
        picks = [gap_match.pick_similar(["Pets", "Health"], shelf, used)["domain"] for _ in range(3)]
        self.assertEqual(picks, ["one.com", "two.com", "one.com"])

    def test_nothing_on_the_topic_is_no_match(self):
        self.assertIsNone(gap_match.pick_similar(["Pets"], {"health": []}, Counter()))
        self.assertIsNone(gap_match.pick_similar([], {"health": [_row("a.com", ["Health"])]}, Counter()))


class AttachTests(TestCase):
    def setUp(self):
        cache.clear()
        self.run_ = AnalysisRun.objects.create(url="https://acme.com", brand_name="Acme")
        stock = [
            _row("spammy.com", ["Health"], da=90, spam=30),
            _row("portal.com", ["News", "Health"], da=80),
            _row("clinic.com", ["Health", "News"], da=50),
            _row("cited.com", ["Health"], da=99),
        ]
        rows = {r["domain"]: r for r in stock}
        self.enterContext(
            patch.object(gap_match.marketplace, "catalogue", return_value={d: (d, 1) for d in rows})
        )
        self.enterContext(
            patch.object(gap_match.marketplace, "listing_row", side_effect=lambda d, _price: rows[d])
        )
        self.label = self.enterContext(patch.object(gap_match, "_label_in_background"))

    def test_each_tier(self):
        DomainTopic.objects.create(domain="webmd.com", topics=["Health"])
        DomainTopic.objects.create(domain="paper.com", topics=[])
        gaps = [
            _gap("cited.com", offer={"id": 1}),
            _gap("webmd.com"),
            _gap("paper.com"),
            _gap("rival.com", is_competitor=True),
        ]
        gap_match.attach(self.run_, gaps)
        self.assertEqual([g.match for g in gaps], ["exact", "similar", "none", None])
        # Mainly about health; never a high-spam site, or one that already has its own row.
        self.assertEqual(gaps[1].similar["domain"], "clinic.com")
        self.assertIsNone(gaps[1].offer)
        self.label.assert_called_once_with(self.run_, ["cited.com"])

    def test_a_site_we_sell_also_gets_an_alternative(self):
        DomainTopic.objects.create(domain="cited.com", topics=["Health"])
        gaps = [_gap("cited.com", offer={"id": 1})]
        gap_match.attach(self.run_, gaps)
        self.assertEqual((gaps[0].match, gaps[0].similar["domain"]), ("exact", "clinic.com"))

    def test_an_unlabelled_site_is_asked_about_and_not_guessed(self):
        gaps = [_gap("new.com")]
        gap_match.attach(self.run_, gaps)
        self.assertIsNone(gaps[0].match)
        self.label.assert_called_once_with(self.run_, ["new.com"])

    def test_with_nothing_for_sale_no_model_is_asked(self):
        with patch.object(gap_match.marketplace, "catalogue", return_value={}):
            gaps = [_gap("new.com")]
            gap_match.attach(self.run_, gaps)
        self.assertEqual(gaps[0].match, "none")
        self.label.assert_not_called()

    def test_labels_are_saved_once(self):
        with patch("core.llm.client.ask_llm", return_value='{"a.com": ["AI"]}'):
            gap_match.label_topics(["a.com", "b.com"])
            gap_match.label_topics(["a.com"])
        self.assertEqual(
            sorted(DomainTopic.objects.values_list("domain", "topics")), [("a.com", ["AI"]), ("b.com", [])]
        )

    def test_a_useless_reply_saves_nothing_so_it_is_asked_again(self):
        with patch("core.llm.client.ask_llm", return_value=""):
            gap_match.label_topics(["a.com"])
        self.assertFalse(DomainTopic.objects.exists())
