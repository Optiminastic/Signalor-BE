"""The "Built with" label in onboarding: two marks or nothing, sign-in needed, public sites only."""

from unittest import mock

from django.core.cache import cache
from django.test import SimpleTestCase, TestCase, override_settings
from rest_framework.test import APIClient

from apps.analyzer.services import site_stack as svc
from apps.analyzer.tests.test_onboarding_profile import OWNER, _as

URL = "/api/analyzer/onboarding/site-stack/"
MEMORY = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
SHOP = "x-shopid: 1\n<script src='https://cdn.shopify.com/a.js'></script>"


class NameStackTests(SimpleTestCase):
    def test_two_marks_name_it(self):
        self.assertEqual(svc.name_stack(SHOP), "Shopify")
        self.assertEqual(svc.name_stack("<a href='/wp-content/x'><a href='/wp-json'>"), "WordPress")
        self.assertEqual(svc.name_stack("/_next/static/a.js self.__next_f.push"), "Next.js")

    def test_one_mark_is_not_proof(self):
        self.assertEqual(svc.name_stack("<script src='https://cdn.shopify.com/a.js'>"), "")

    def test_a_stray_mark_does_not_beat_the_real_platform(self):
        page = "cdn.shopify.com framerusercontent.com data-framer-name"
        self.assertEqual(svc.name_stack(page), "Framer")

    def test_nothing_known(self):
        self.assertEqual(svc.name_stack("<h1>Hello</h1>"), "")


@override_settings(CACHES=MEMORY)
class SiteStackTests(SimpleTestCase):
    def setUp(self):
        cache.clear()

    def test_the_homepage_is_read_once_per_site(self):
        with mock.patch.object(svc, "_read", return_value=(True, SHOP)) as read:
            self.assertEqual(svc.site_stack("acme.com/shoes"), {"stack": "Shopify", "found": True})
            self.assertEqual(svc.site_stack("https://acme.com")["stack"], "Shopify")
        read.assert_called_once_with("https://acme.com/")

    def test_a_site_that_refuses_us_is_found_but_not_named(self):
        for status, found in ((403, True), (404, False), (500, False)):
            cache.clear()
            resp = mock.MagicMock(ok=False, status_code=status)
            with mock.patch.object(svc, "guarded_session") as session:
                session.return_value.get.return_value = resp
                self.assertEqual(svc.site_stack("acme.com"), {"stack": "", "found": found})

    def test_private_addresses_are_never_fetched(self):
        self.assertEqual(svc.site_stack("http://127.0.0.1:8000"), svc.NOTHING)

    def test_half_typed_addresses_are_ignored(self):
        with mock.patch.object(svc, "_read") as read:
            self.assertEqual(svc.site_stack("acme"), svc.NOTHING)
            self.assertEqual(svc.site_stack("http://[bad"), svc.NOTHING)
        read.assert_not_called()


@override_settings(CACHES=MEMORY)
class SiteStackAccessTests(TestCase):
    def test_sign_in_is_needed(self):
        with mock.patch("apps.analyzer.views.site_stack.site_stack") as stack:
            resp = APIClient().post(URL, {"url": "acme.com", "email": OWNER}, format="json")
        self.assertIn(resp.status_code, (401, 403))
        stack.assert_not_called()

    def test_a_signed_in_caller_gets_the_name(self):
        with (
            _as(OWNER),
            mock.patch("core.auth.identity.verified_email", return_value=OWNER),
            mock.patch(
                "apps.analyzer.views.site_stack.site_stack", return_value={"stack": "Shopify", "found": True}
            ),
        ):
            resp = APIClient().post(URL, {"url": "acme.com"}, format="json")
        self.assertEqual(resp.json(), {"stack": "Shopify", "found": True})
