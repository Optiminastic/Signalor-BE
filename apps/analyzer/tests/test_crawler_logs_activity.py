"""Crawler activity says which AI bot read which page, not only the two totals."""

from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from apps.analyzer.models import CrawlerHit
from apps.analyzer.services import crawler_logs
from apps.organizations.models import Organization


class PagesByBotTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", owner_email="o@acme.com")

    def hit(self, path, bot, times=1, org=None, days_ago=0):
        when = timezone.now() - timedelta(days=days_ago)
        for _ in range(times):
            CrawlerHit.objects.create(organization=org or self.org, path=path, bot=bot, hit_at=when)

    def test_each_page_lists_its_visits_by_bot(self):
        self.hit("/pricing", "gptbot", 3)
        self.hit("/pricing", "claudebot")
        self.hit("/", "gptbot", 2)
        pages = crawler_logs.activity(self.org)["pages"]
        self.assertEqual(
            pages,
            [
                {"path": "/pricing", "hits": 4, "bots": {"gptbot": 3, "claudebot": 1}},
                {"path": "/", "hits": 2, "bots": {"gptbot": 2}},
            ],
        )

    def test_other_brands_and_old_visits_are_left_out(self):
        other = Organization.objects.create(name="Other", owner_email="x@other.com")
        self.hit("/", "gptbot", 2)
        self.hit("/", "gptbot", 5, org=other)
        self.hit("/", "claudebot", 5, days_ago=60)
        pages = crawler_logs.activity(self.org)["pages"]
        self.assertEqual(pages, [{"path": "/", "hits": 2, "bots": {"gptbot": 2}}])

    def test_no_visits_gives_no_pages(self):
        self.assertEqual(crawler_logs.activity(self.org)["pages"], [])
