"""
Connectors (Composio): the provider adapter, per-brand scoping, read-only enforcement, API and tools.

No test reaches Composio: the HTTP session or the whole provider is replaced.

Run: python manage.py test apps.growth_agent.tests.test_connectors --settings=config.settings.test
"""

from unittest import mock

from django.test import SimpleTestCase, override_settings

from ..models import GrowthProgram
from ..services.agent import app_tools, policy
from ..services.connectors import service
from ..services.connectors.provider import (
    KEY_PROBLEM,
    ActionInfo,
    ComposioProvider,
    Connection,
    ConnectorError,
    configured,
    valid_slug,
)
from .test_api import OTHER_EMAIL, PRO_EMAIL, GrowthApiTestCase

CONFIGURED = "apps.growth_agent.services.connectors.service.configured"


def reply(status=200, body=None):
    response = mock.Mock(status_code=status, content=b"x")
    response.json.return_value = body if body is not None else {}
    return response


class FakeProvider:
    """One brand has Webflow connected; another brand has Notion."""

    def __init__(self, mine="signalor-org-1"):
        self.mine = mine
        self.executed = []
        self.removed = []
        self.linked = []

    def connections(self, user_id):
        if user_id == self.mine:
            return [Connection("c1", "webflow", "ACTIVE"), Connection("c0", "hubspot", "EXPIRED")]
        return [Connection("other", "notion", "ACTIVE")]

    def actions(self, toolkit, query):
        return [
            ActionInfo("WEBFLOW_LIST_ITEMS", "List items", "Lists CMS items", toolkit, True, {"limit": {}}),
            ActionInfo("WEBFLOW_DELETE_ITEM", "Delete item", "Deletes", toolkit, False, {}),
        ]

    def action(self, slug):
        return {a.slug: a for a in self.actions("webflow", "")}.get(slug) or (
            ActionInfo("NOTION_READ", "Read", "", "notion", True, {}) if slug == "NOTION_READ" else None
        )

    def execute(self, slug, user_id, arguments):
        self.executed.append((slug, user_id, arguments))
        return {"items": [{"name": "Pricing page"}]}

    def connect_link(self, toolkit, user_id, callback_url):
        self.linked.append((toolkit, user_id, callback_url))
        return "https://connect.composio.dev/link/abc"

    def disconnect(self, connection_id):
        self.removed.append(connection_id)


class ProviderTests(SimpleTestCase):
    def provider(self, *replies):
        session = mock.Mock()
        session.request.side_effect = list(replies)
        return ComposioProvider("key", session), session

    def test_only_what_the_provider_tags_read_only_is_a_read(self):
        items = [
            {"slug": "A", "tags": ["readOnlyHint"], "toolkit": {"slug": "Webflow"}},
            {"slug": "B", "tags": ["readOnlyHint", "destructiveHint"]},
            {"slug": "C", "tags": []},
            {"slug": "D"},
        ]
        provider, _ = self.provider(reply(body={"items": items}))
        found = provider.actions("webflow", "items")
        self.assertEqual(
            [(a.slug, a.read_only) for a in found], [("A", True), ("B", False), ("C", False), ("D", False)]
        )
        self.assertEqual(found[0].toolkit, "webflow")

    def test_the_key_goes_in_a_header_and_errors_are_worded_for_people(self):
        provider, session = self.provider(reply(status=422, body={"error": {"message": "No access"}}))
        with self.assertRaisesMessage(ConnectorError, "No access"):
            provider.connections("signalor-org-1")
        self.assertEqual(session.request.call_args.kwargs["headers"], {"x-api-key": "key"})

    def test_a_refused_key_never_shows_the_providers_words(self):
        for refused in (401, 403):
            body = {"error": {"message": "Invalid API key: ck_**abcd"}}
            provider, _ = self.provider(reply(status=refused, body=body))
            with self.assertRaises(ConnectorError) as raised:
                provider.connections("signalor-org-1")
            self.assertEqual(str(raised.exception), KEY_PROBLEM)
            self.assertNotIn("ck_", str(raised.exception))

    def test_an_unreachable_service_is_one_clear_error(self):
        import requests

        session = mock.Mock()
        session.request.side_effect = requests.ConnectionError("dns")
        with self.assertRaisesMessage(ConnectorError, "could not be reached"):
            ComposioProvider("key", session).connections("u")

    def test_a_sign_in_link_must_be_https(self):
        provider, _ = self.provider(
            reply(body={"items": [{"id": "ac1", "status": "ENABLED"}]}),
            reply(body={"redirect_url": "http://x"}),
        )
        with self.assertRaises(ConnectorError):
            provider.connect_link("webflow", "u", "https://signalor.ai/x")

    def test_slugs_are_checked_before_they_reach_a_url(self):
        self.assertEqual(valid_slug("WEBFLOW_LIST_ITEMS"), "WEBFLOW_LIST_ITEMS")
        for bad in ("../auth_configs", "a/b", "a b", "", None):
            self.assertIsNone(valid_slug(bad))

    def test_no_key_means_no_provider(self):
        with override_settings(COMPOSIO_API_KEY=""):
            self.assertIsNone(configured())
        with override_settings(COMPOSIO_API_KEY="k"):
            self.assertIsNotNone(configured())


class ConnectorsTestCase(GrowthApiTestCase):
    def setUp(self):
        super().setUp()
        self.program = GrowthProgram.objects.create(
            organization=self.pro_org, created_by_email=PRO_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        self.fake = FakeProvider(mine=service.user_id_for(self.pro_org))
        patcher = mock.patch(CONFIGURED, return_value=self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)


class ServiceTests(ConnectorsTestCase):
    def test_cards_show_featured_apps_with_this_brands_state(self):
        cards = {c.slug: c for c in service.cards(self.pro_org)}
        self.assertTrue(cards["webflow"].connected)
        self.assertEqual((cards["hubspot"].connected, cards["hubspot"].status), (False, "EXPIRED"))
        self.assertFalse(cards["notion"].connected)  # another brand's Notion is not ours
        self.assertEqual(cards["webflow"].logo_url, "https://logos.composio.dev/api/webflow")

    def test_analytics_code_and_store_apps_are_offered_and_not_connected_yet(self):
        cards = {c.slug: c for c in service.cards(self.pro_org)}
        for slug, name in (
            ("googleanalytics", "Google Analytics"),
            ("github", "GitHub"),
            ("shopify", "Shopify"),
        ):
            self.assertEqual(cards[slug].name, name)
            self.assertFalse(cards[slug].connected)
            self.assertEqual(cards[slug].logo_url, f"https://logos.composio.dev/api/{slug}")

    @override_settings(GROWTH_AGENT_APP_URL="https://signalor.ai/")
    def test_connect_uses_the_brands_own_id_and_our_own_return_page(self):
        url = service.connect(self.pro_org, "Webflow")
        toolkit, user_id, callback = self.fake.linked[0]
        self.assertEqual(url, "https://connect.composio.dev/link/abc")
        self.assertEqual((toolkit, user_id), ("webflow", f"signalor-org-{self.pro_org.pk}"))
        self.assertEqual(callback, f"https://signalor.ai/dashboard/{self.pro_org.slug}/integrations")
        with self.assertRaisesMessage(ConnectorError, "not a product name"):
            service.connect(self.pro_org, "../x")

    def test_disconnect_only_removes_this_brands_connections(self):
        self.assertEqual(service.disconnect(self.pro_org, "webflow"), 1)
        self.assertEqual(self.fake.removed, ["c1"])
        self.assertEqual(
            service.disconnect(self.pro_org, "notion"), 0
        )  # that Notion belongs to another brand

    def test_only_read_actions_of_a_connected_app_are_offered(self):
        found = service.find_read_actions(self.pro_org, "webflow", "items")
        self.assertEqual([a.slug for a in found], ["WEBFLOW_LIST_ITEMS"])
        with self.assertRaisesMessage(ConnectorError, "not connected"):
            service.find_read_actions(self.pro_org, "notion", "")

    def test_a_write_or_another_brands_app_can_never_be_run(self):
        self.assertIn("Pricing page", service.read(self.pro_org, "WEBFLOW_LIST_ITEMS", {"limit": 5}))
        self.assertEqual(
            self.fake.executed, [("WEBFLOW_LIST_ITEMS", f"signalor-org-{self.pro_org.pk}", {"limit": 5})]
        )
        with self.assertRaisesMessage(ConnectorError, "changes data"):
            service.read(self.pro_org, "WEBFLOW_DELETE_ITEM", {})
        with self.assertRaisesMessage(ConnectorError, "not connected"):
            service.read(self.pro_org, "NOTION_READ", {})
        with self.assertRaisesMessage(ConnectorError, "does not exist"):
            service.read(self.pro_org, "../tools", {})
        self.assertEqual(len(self.fake.executed), 1)


class ToolTests(ConnectorsTestCase):
    def test_the_agent_reads_connected_apps_in_chat_only(self):
        for name in ("list_connected_apps", "find_app_actions", "read_from_app"):
            self.assertIn(name, policy.CHAT.allowed_names())
            self.assertNotIn(name, policy.ROUTINE.allowed_names())

    def test_tools_list_find_and_read(self):
        with mock.patch("apps.growth_agent.services.agent.app_tools.configured", return_value=self.fake):
            listed = app_tools.list_connected_apps(self.program, {})
        self.assertEqual(listed.data["connected"], [{"app": "webflow", "name": "Webflow"}])
        found = app_tools.find_app_actions(self.program, {"app": "webflow", "query": "items"})
        self.assertEqual([a["action"] for a in found.data["actions"]], ["WEBFLOW_LIST_ITEMS"])
        read = app_tools.read_from_app(self.program, {"action": "WEBFLOW_LIST_ITEMS", "arguments": {}})
        self.assertIn("Pricing page", read.data["result"])

    def test_a_write_comes_back_as_a_refusal_not_a_crash(self):
        refused = app_tools.read_from_app(self.program, {"action": "WEBFLOW_DELETE_ITEM"})
        self.assertFalse(refused.ok)
        self.assertIn("changes data", refused.message)


class ApiTests(ConnectorsTestCase):
    VIEW_CONFIGURED = "apps.growth_agent.views_connectors.configured"

    def path(self, *rest, slug=None):
        return "/".join([f"/api/growth/programs/{slug or self.pro_org.slug}/connectors", *rest]) + "/"

    def test_list_connect_and_disconnect(self):
        with mock.patch(self.VIEW_CONFIGURED, return_value=self.fake):
            listed = self.signed("GET", self.path(), PRO_EMAIL)
        self.assertTrue(listed.data["available"])
        self.assertIn("webflow", [a["slug"] for a in listed.data["apps"]])
        linked = self.signed("POST", self.path("notion", "connect"), PRO_EMAIL)
        self.assertEqual(linked.data, {"url": "https://connect.composio.dev/link/abc"})
        removed = self.signed("POST", self.path("webflow", "disconnect"), PRO_EMAIL)
        self.assertEqual(removed.data, {"removed": 1})

    def test_without_a_key_the_section_is_simply_not_available(self):
        with mock.patch(self.VIEW_CONFIGURED, return_value=None):
            listed = self.signed("GET", self.path(), PRO_EMAIL)
        self.assertEqual(listed.data, {"available": False, "apps": []})

    def test_a_provider_error_is_a_readable_409(self):
        self.fake.connect_link = mock.Mock(side_effect=ConnectorError("No access"))
        response = self.signed("POST", self.path("notion", "connect"), PRO_EMAIL)
        self.assertEqual((response.status_code, response.data["detail"]), (409, "No access"))

    def test_another_owner_cannot_touch_this_brands_apps(self):
        for method, path in (
            ("GET", self.path()),
            ("POST", self.path("webflow", "connect")),
            ("POST", self.path("webflow", "disconnect")),
        ):
            self.assertIn(self.signed(method, path, OTHER_EMAIL).status_code, (403, 404), path)
        self.assertEqual((self.fake.removed, self.fake.linked), ([], []))


class StatusLineTests(GrowthApiTestCase):
    """Connected apps show in the composer's "tools connected" line."""

    def setUp(self):
        super().setUp()
        self.program = GrowthProgram.objects.create(
            organization=self.pro_org, created_by_email=PRO_EMAIL, status=GrowthProgram.Status.ACTIVE
        )
        self.mine = f"signalor-org-{self.pro_org.pk}"

    def test_only_live_apps_are_named(self):
        with mock.patch(CONFIGURED, return_value=FakeProvider(self.mine)):
            self.assertEqual(service.connected_names(self.pro_org), [("webflow", "Webflow")])

    def test_another_brands_apps_are_never_named(self):
        with mock.patch(CONFIGURED, return_value=FakeProvider(self.mine)):
            self.assertEqual(service.connected_names(self.other_org), [("notion", "Notion")])
            self.assertNotIn(("notion", "Notion"), service.connected_names(self.pro_org))

    def test_no_key_or_a_failing_provider_names_nothing_and_never_raises(self):
        with mock.patch(CONFIGURED, return_value=None):
            self.assertEqual(service.connected_names(self.pro_org), [])
        broken = FakeProvider(self.mine)
        broken.connections = mock.Mock(side_effect=ConnectorError("down"))
        with mock.patch(CONFIGURED, return_value=broken):
            self.assertEqual(service.connected_names(self.pro_org), [])

    def test_the_agent_status_lists_connected_apps_after_the_brands_own_tools(self):
        from ..services.agent.status import agent_status

        with mock.patch(CONFIGURED, return_value=FakeProvider(self.mine)):
            connected = agent_status(self.program)["connected"]
        self.assertEqual(connected[-1], {"key": "webflow", "label": "Webflow"})

    def test_the_tool_search_uses_the_current_parameter_name(self):
        session = mock.Mock()
        session.request.return_value = reply(body={"items": []})
        ComposioProvider("key", session).actions("webflow", "items")
        params = session.request.call_args.kwargs["params"]
        self.assertEqual(params["query"], "items")
        self.assertNotIn("search", params)
