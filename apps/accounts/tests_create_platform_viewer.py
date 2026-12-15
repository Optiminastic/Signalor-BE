"""create_platform_viewer: makes the staff viewer's website login via the site's sign-up."""

import io
import json
import urllib.error
from unittest.mock import MagicMock, patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import SimpleTestCase, override_settings

VIEWER = "signalor@optiminastic.com"
CMD = "apps.accounts.management.commands.create_platform_viewer"
GOOD = "a-long-test-passphrase"


@override_settings(PLATFORM_VIEWER_EMAILS=[VIEWER], BETTER_AUTH_ISSUER="https://signalor.ai")
class CreatePlatformViewerTests(SimpleTestCase):
    def _run(self, *passwords: str, email: str = VIEWER, urlopen=None):
        urlopen = urlopen or MagicMock()
        with (
            patch(f"{CMD}.getpass.getpass", side_effect=list(passwords)),
            patch(f"{CMD}.urllib.request.urlopen", urlopen),
        ):
            call_command("create_platform_viewer", email, stdout=io.StringIO())
        return urlopen

    def test_signs_up_through_the_website_with_its_own_origin(self):
        urlopen = self._run(GOOD, GOOD)
        request = urlopen.call_args.args[0]
        self.assertEqual(request.full_url, "https://signalor.ai/api/auth/sign-up/email")
        self.assertEqual(request.get_header("Origin"), "https://signalor.ai")
        self.assertEqual(json.loads(request.data)["email"], VIEWER)

    def test_refuses_an_email_that_is_not_a_viewer(self):
        with self.assertRaisesMessage(CommandError, "isn't in PLATFORM_VIEWER_EMAILS"):
            self._run(GOOD, GOOD, email="someone@else.test")

    def test_refuses_short_or_mismatched_passwords_without_calling_the_site(self):
        urlopen = MagicMock()
        with self.assertRaisesMessage(CommandError, "at least 12"):
            self._run("short", urlopen=urlopen)
        with self.assertRaisesMessage(CommandError, "don't match"):
            self._run(GOOD, GOOD + "x", urlopen=urlopen)
        urlopen.assert_not_called()

    def test_existing_account_gets_a_plain_message(self):
        body = io.BytesIO(b'{"message": "User already exists. Use another email."}')
        error = urllib.error.HTTPError("u", 422, "Unprocessable", {}, body)
        with self.assertRaisesMessage(CommandError, "already has a login"):
            self._run(GOOD, GOOD, urlopen=MagicMock(side_effect=error))
