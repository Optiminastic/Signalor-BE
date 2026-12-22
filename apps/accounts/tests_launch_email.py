"""The launch announcement: sent from hello@signalor.ai for this campaign only.

The command defaults to a dry run, sends one message per recipient (never a shared
To or CC line), and refuses a large live send unless the operator typed the count
they saw in the dry run.
"""

import io
import tempfile
from pathlib import Path
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, override_settings

from apps.accounts import launch_email

SEND = "apps.accounts.management.commands.send_launch_email.send"


def _run(*args: str) -> str:
    out = io.StringIO()
    call_command("send_launch_email", *args, stdout=out)
    return out.getvalue()


def _csv(text: str) -> str:
    handle = tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8")
    handle.write(text)
    handle.close()
    return handle.name


class TemplateTests(SimpleTestCase):
    def setUp(self):
        self.html, self.plain = launch_email.render()

    def test_it_is_sent_from_hello_at_signalor(self):
        self.assertEqual(launch_email.FROM_EMAIL, "Signalor <hello@signalor.ai>")

    def test_both_bodies_carry_the_links(self):
        for body in (self.html, self.plain):
            self.assertIn(launch_email.SIGN_UP_URL, body)
            self.assertIn(launch_email.SIGN_IN_URL, body)
            self.assertIn("https://get.signalor.ai", body)

    def test_the_html_has_the_video_first_and_the_brand_mark(self):
        self.assertLess(self.html.index("signalor-agent.gif"), self.html.index("Now live"))
        self.assertIn("signalor-mark.png", self.html)

    def test_the_footer_tells_people_how_to_opt_out(self):
        self.assertIn("unsubscribe", self.html.lower())
        self.assertIn("unsubscribe", self.plain.lower())

    def test_the_copy_is_plain_ascii(self):
        self.assertTrue(launch_email.SUBJECT.isascii())
        self.assertTrue(self.html.isascii())
        self.assertTrue(self.plain.isascii())


class RecipientTests(SimpleTestCase):
    def test_invalid_duplicate_and_suppressed_addresses_are_set_aside(self):
        plan = launch_email.plan_recipients(
            ["A@x.com", "a@x.com", "not-an-email", "b@x.com", "c@x.com", ""],
            suppressed=["C@x.com"],
        )
        self.assertEqual(plan.valid, ["a@x.com", "b@x.com"])
        self.assertEqual(plan.invalid, ["not-an-email"])
        self.assertEqual(plan.suppressed, ["c@x.com"])
        self.assertEqual(plan.duplicates, ["a@x.com"])

    def test_csv_with_an_email_header_uses_that_column(self):
        path = _csv("brand_name,Email\nAcme,a@x.com\nGlobex,b@x.com\n")
        self.assertEqual(launch_email.read_emails(Path(path)), ["a@x.com", "b@x.com"])

    def test_csv_without_a_header_uses_the_first_column(self):
        path = _csv("a@x.com,Acme\nb@x.com,Globex\n")
        self.assertEqual(launch_email.read_emails(Path(path)), ["a@x.com", "b@x.com"])


class CommandTests(SimpleTestCase):
    def test_it_is_a_dry_run_unless_told_to_send(self):
        with mock.patch(SEND) as send:
            out = _run("--to", "a@x.com", "b@x.com")
        send.assert_not_called()
        self.assertIn("DRY RUN", out)
        self.assertIn("2 recipient", out)

    def test_sending_goes_out_one_message_per_person_from_hello(self):
        with (
            mock.patch(SEND, return_value=True) as send,
            mock.patch("apps.accounts.management.commands.send_launch_email.time.sleep"),
        ):
            _run("--to", "a@x.com", "b@x.com", "--send")
        self.assertEqual(send.call_count, 2)
        for call, address in zip(send.call_args_list, ["a@x.com", "b@x.com"], strict=True):
            self.assertEqual(call.args[0], address)
            self.assertEqual(call.kwargs["from_email"], "Signalor <hello@signalor.ai>")
            self.assertEqual(call.args[1], launch_email.SUBJECT)

    @override_settings(DEFAULT_FROM_EMAIL="noreply@signalor.ai")
    def test_the_site_wide_default_sender_is_left_alone(self):
        from django.conf import settings

        with (
            mock.patch(SEND, return_value=True),
            mock.patch("apps.accounts.management.commands.send_launch_email.time.sleep"),
        ):
            _run("--to", "a@x.com", "--send")
        self.assertEqual(settings.DEFAULT_FROM_EMAIL, "noreply@signalor.ai")

    def test_a_live_send_to_more_than_five_needs_the_count_to_be_confirmed(self):
        people = [f"p{n}@x.com" for n in range(6)]
        with mock.patch(SEND) as send:
            with self.assertRaises(CommandError):
                _run("--to", *people, "--send")
            with self.assertRaises(CommandError):
                _run("--to", *people, "--send", "--confirm-count", "5")
        send.assert_not_called()

    def test_the_right_count_lets_a_large_send_through(self):
        people = [f"p{n}@x.com" for n in range(6)]
        with (
            mock.patch(SEND, return_value=True) as send,
            mock.patch("apps.accounts.management.commands.send_launch_email.time.sleep"),
        ):
            _run("--to", *people, "--send", "--confirm-count", "6")
        self.assertEqual(send.call_count, 6)

    def test_suppressed_addresses_are_never_emailed(self):
        suppress = _csv("email\nb@x.com\n")
        with (
            mock.patch(SEND, return_value=True) as send,
            mock.patch("apps.accounts.management.commands.send_launch_email.time.sleep"),
        ):
            _run("--to", "a@x.com", "b@x.com", "--suppress", suppress, "--send")
        self.assertEqual([c.args[0] for c in send.call_args_list], ["a@x.com"])

    def test_a_failed_send_is_reported_and_the_run_carries_on(self):
        with (
            mock.patch(SEND, side_effect=[False, True]) as send,
            mock.patch("apps.accounts.management.commands.send_launch_email.time.sleep"),
        ):
            out = _run("--to", "a@x.com", "b@x.com", "--send")
        self.assertEqual(send.call_count, 2)
        self.assertIn("sent 1", out)
        self.assertIn("failed 1", out)
        self.assertIn("a@x.com", out)

    def test_no_recipients_is_an_error(self):
        with self.assertRaises(CommandError):
            _run()
        with self.assertRaises(CommandError):
            _run("--to", "not-an-email")
