"""Dashboard reads use the polling limit; writes and generating reads stay strict.

Found 2026-12-01: GET prompts and GET competitors used the 10/minute "expensive"
limit, so normal dashboard navigation hit 429 and cards rendered empty."""

from django.test import SimpleTestCase
from rest_framework.request import Request
from rest_framework.test import APIRequestFactory

from apps.analyzer.views.autofix import AutoFixView
from apps.analyzer.views.backlinks import BacklinkOrderListCreateView, RunBacklinkFreeView
from apps.analyzer.views.blog import BlogComposerTopicsView
from apps.analyzer.views.brand import BrandKitView
from apps.analyzer.views.competitors import CompetitorListCreateView
from apps.analyzer.views.prompts import (
    PromptListCreateView,
    PromptOpportunitiesView,
    PromptSchemaView,
    PromptWikipediaDraftView,
)
from apps.analyzer.views.technical import IndexNowView
from core.permissions.throttling import ExpensiveThrottle, PollingThrottle

CHEAP_READS = [
    AutoFixView,
    BacklinkOrderListCreateView,
    CompetitorListCreateView,
    PromptListCreateView,
    PromptOpportunitiesView,
    PromptSchemaView,
    PromptWikipediaDraftView,
    IndexNowView,
]
# Their GET generates something (AI call, PDF), so it stays strictly limited.
GENERATING_READS = [RunBacklinkFreeView, BlogComposerTopicsView, BrandKitView]

factory = APIRequestFactory()


def throttle_types(view_cls, method: str) -> set[type]:
    view = view_cls()
    view.request = Request(getattr(factory, method)("/"))
    return {type(t) for t in view.get_throttles()}


class ReadThrottleTests(SimpleTestCase):
    def test_cheap_reads_use_the_polling_limit(self):
        for view_cls in CHEAP_READS:
            with self.subTest(view=view_cls.__name__):
                self.assertEqual(throttle_types(view_cls, "get"), {PollingThrottle})

    def test_writes_on_those_views_keep_the_strict_limit(self):
        for view_cls in CHEAP_READS:
            with self.subTest(view=view_cls.__name__):
                self.assertEqual(throttle_types(view_cls, "post"), {ExpensiveThrottle})

    def test_generating_reads_stay_strict(self):
        for view_cls in GENERATING_READS:
            with self.subTest(view=view_cls.__name__):
                self.assertEqual(throttle_types(view_cls, "get"), {ExpensiveThrottle})
