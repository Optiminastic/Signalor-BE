"""The Slack message sent when an agency shares a Plan deliverable with the client."""

from unittest.mock import patch

from django.test import SimpleTestCase, TestCase

from apps.integrations.models import Integration
from apps.integrations.services.slack import blocks, notify
from apps.organizations.models import Organization

URL = "https://signalor.ai/dashboard/acme/plan"


def shared(**over):
    kwargs = {
        "brand": "Acme",
        "title": "TECH-03 · /llms.txt Creation",
        "client_part": "Add it to the site's pages",
        "plan_url": URL,
    }
    kwargs.update(over)
    return blocks.deliverable_shared_blocks(**kwargs)


class SharedBlocksTests(SimpleTestCase):
    def test_it_names_the_brand_the_deliverable_and_what_the_client_does(self):
        text = str(shared())
        self.assertIn("Acme", text)
        self.assertIn("TECH-03", text)
        self.assertIn("Add it to the site's pages", text)

    def test_it_links_to_the_plan(self):
        last = shared()[-1]
        self.assertEqual(last["type"], "actions")
        self.assertEqual(last["elements"][0]["url"], URL)

    def test_no_client_line_when_there_is_nothing_for_the_client_to_do(self):
        self.assertNotIn("What we need", str(shared(client_part="")))

    def test_slack_markup_in_a_title_cannot_ping_or_link(self):
        """Titles come from audit findings and hand-typed rows."""
        text = str(shared(title="<!channel> see <https://evil.test|this> & more"))
        self.assertNotIn("<!channel>", text)
        self.assertNotIn("<https://evil.test", text)
        self.assertIn("&lt;!channel&gt;", text)
        self.assertIn("&amp; more", text)


class NotifySharedTests(TestCase):
    def setUp(self):
        self.org = Organization.objects.create(name="Acme", url="https://acme.com", owner_email="o@acme.com")

    def connect(self, **meta):
        integration = Integration(
            organization=self.org, provider=Integration.Provider.SLACK, is_active=True, metadata=meta
        )
        integration.set_access_token("xoxb-test")
        integration.save()

    def call(self):
        return notify.notify_deliverable_shared(
            self.org.pk, brand="Acme", title="TECH-03 · x", client_part="Do it", plan_url=URL
        )

    def test_nothing_is_sent_when_slack_is_not_connected(self):
        with patch.object(notify.slack_client, "post_message") as post:
            self.assertFalse(self.call())
        post.assert_not_called()

    def test_it_posts_to_the_brands_channel(self):
        self.connect(channel_id="C123")
        with patch.object(notify.slack_client, "post_message") as post:
            self.assertTrue(self.call())
        self.assertEqual(post.call_args.kwargs["channel"], "C123")

    def test_a_connection_with_no_channel_sends_nothing(self):
        self.connect()
        with patch.object(notify.slack_client, "post_message") as post:
            self.assertFalse(self.call())
        post.assert_not_called()

    def test_a_slack_outage_reports_false_instead_of_raising(self):
        self.connect(channel_id="C123")
        with patch.object(notify.slack_client, "post_message", side_effect=RuntimeError("down")):
            self.assertFalse(self.call())
