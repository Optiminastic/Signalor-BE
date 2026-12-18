"""The deletion-code email template and how it is sent.

Run: manage.py test apps.accounts.tests_delete_code_email --settings=config.settings.test
"""

from django.core import mail
from django.test import SimpleTestCase, TestCase

from apps.accounts.delete_code_email import delete_code_email_html
from apps.accounts.delete_codes import send_code_email


class TemplateTests(SimpleTestCase):
    def test_it_shows_the_code_what_is_deleted_and_the_expiry(self):
        html = delete_code_email_html("742357", "your account", 10)
        self.assertIn("742357", html)
        self.assertIn("delete your account", html)
        self.assertIn("10 minutes", html)
        self.assertIn("signalor", html)

    def test_it_has_no_links_so_nothing_can_leak_the_code(self):
        html = delete_code_email_html("742357", "your account", 10)
        self.assertNotIn("href", html)
        self.assertNotIn("<script", html)

    def test_a_brand_name_cannot_inject_markup(self):
        html = delete_code_email_html("742357", 'the brand <script>alert(1)</script> & "x"', 10)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertIn("&amp;", html)

    def test_only_a_digit_code_is_accepted(self):
        for bad in ("", "12", "abcdef", "12 345", "123456789", '1"><b>'):
            with self.subTest(code=bad), self.assertRaises(ValueError):
                delete_code_email_html(bad, "your account", 10)


class SendTests(TestCase):
    def test_the_email_has_a_plain_text_part_and_the_html_template(self):
        send_code_email("owner@example.test", "742357", "your account")

        message = mail.outbox[0]
        self.assertIn("742357", message.body)
        html = [content for content, kind in message.alternatives if kind == "text/html"]
        self.assertEqual(len(html), 1)
        self.assertIn("742357", html[0])
        self.assertIn("Your deletion code", html[0])
