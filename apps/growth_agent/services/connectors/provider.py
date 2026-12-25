"""
The connector port and its Composio adapter.

Three things are decided here, never by the model:

- Whose account: every call carries the brand's own provider user id, derived
  from the organization's id on the server.
- Read or write: an action is a read only when the provider itself tags it
  read-only. No tag, an unknown tag or a destructive tag all mean "write".
- Which endpoint: a toolkit or action name is checked against ``SLUG`` before it
  is put in a URL path.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Any, Protocol

import requests
from django.conf import settings

logger = logging.getLogger("apps")

BASE_URL = "https://backend.composio.dev/api/v3"
TIMEOUT_SECONDS = 30
SLUG = re.compile(r"^[A-Za-z0-9_\-]{1,120}$")
LIVE = "ACTIVE"
MAX_DESCRIPTION = 400
MAX_ERROR = 300
PAGE_SIZE = 100
TOOLS_PAGE_SIZE = 40
UNREACHABLE = "The integration service could not be reached."
# Statuses that mean the provider did not accept this server's own API key.
KEY_REFUSED = frozenset({401, 403})
KEY_PROBLEM = (
    "More apps are not available right now: this site's link to the integration service needs "
    "attention. Nothing is wrong with your account."
)
REFUSED = "The integration service refused that."


class ConnectorError(Exception):
    """A provider failure, already worded for a person."""


class NotConnected(ConnectorError):
    """The brand has not connected this product yet. ``toolkit`` is its key, so the chat
    can offer a connect button instead of only describing where to go."""

    def __init__(self, toolkit: str) -> None:
        super().__init__(f"{toolkit} is not connected for this brand. Connect it on the Integrations page.")
        self.toolkit = toolkit


@dataclass(frozen=True)
class Connection:
    id: str
    toolkit: str
    status: str

    @property
    def live(self) -> bool:
        return self.status == LIVE


@dataclass(frozen=True)
class ActionInfo:
    slug: str
    name: str
    description: str
    toolkit: str
    read_only: bool
    parameters: dict[str, Any]


def valid_slug(value: object) -> str | None:
    text = str(value or "").strip()
    return text if SLUG.match(text) else None


class ConnectorProvider(Protocol):
    def connections(self, user_id: str) -> list[Connection]: ...

    def actions(self, toolkit: str, query: str) -> list[ActionInfo]: ...

    def action(self, slug: str) -> ActionInfo | None: ...

    def execute(self, slug: str, user_id: str, arguments: dict[str, Any]) -> Any: ...

    def connect_link(self, toolkit: str, user_id: str, callback_url: str) -> str: ...

    def disconnect(self, connection_id: str) -> None: ...


def _action_of(raw: dict[str, Any]) -> ActionInfo:
    toolkit = raw.get("toolkit") or {}
    tags = raw.get("tags") or []
    return ActionInfo(
        slug=str(raw.get("slug", "")),
        name=str(raw.get("name", "")),
        description=str(raw.get("description", ""))[:MAX_DESCRIPTION],
        toolkit=str(toolkit.get("slug", "")).lower() if isinstance(toolkit, dict) else "",
        read_only="readOnlyHint" in tags and "destructiveHint" not in tags,
        parameters=raw.get("input_parameters") or {},
    )


def _message_of(response: requests.Response) -> str:
    try:
        error = response.json().get("error") or {}
        text = str(error.get("message") or "") if isinstance(error, dict) else ""
    except ValueError:
        text = ""
    return (text or REFUSED)[:MAX_ERROR]


class ComposioProvider:
    def __init__(self, api_key: str, session: requests.Session | None = None) -> None:
        self._key = api_key
        self._session = session or requests.Session()  # injected by tests

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        try:
            response = self._session.request(
                method,
                f"{BASE_URL}{path}",
                headers={"x-api-key": self._key},
                timeout=TIMEOUT_SECONDS,
                **kwargs,
            )
        except requests.RequestException as exc:
            raise ConnectorError(UNREACHABLE) from exc
        if response.status_code in KEY_REFUSED:
            # Our own key was refused: an operator problem. The provider's words name the key
            # (masked), so they are never passed on; the owner gets a fixed message.
            logger.error("composio refused the API key: %s %s -> %s", method, path, response.status_code)
            raise ConnectorError(KEY_PROBLEM)
        if response.status_code >= 400:
            # The body can echo arguments back, so only the status is logged.
            logger.warning("composio %s %s -> %s", method, path, response.status_code)
            raise ConnectorError(_message_of(response))
        return response.json() if response.content else {}

    def connections(self, user_id: str) -> list[Connection]:
        data = self._request("GET", "/connected_accounts", params={"user_ids": user_id, "limit": PAGE_SIZE})
        return [
            Connection(
                id=str(item.get("id", "")),
                toolkit=str((item.get("toolkit") or {}).get("slug", "")).lower(),
                status=str(item.get("status", "")),
            )
            for item in data.get("items", [])
        ]

    def actions(self, toolkit: str, query: str) -> list[ActionInfo]:
        params: dict[str, Any] = {"toolkit_slug": toolkit, "limit": TOOLS_PAGE_SIZE}
        if query:
            params["query"] = query  # ``search`` is deprecated at the provider
        data = self._request("GET", "/tools", params=params)
        return [_action_of(item) for item in data.get("items", [])]

    def action(self, slug: str) -> ActionInfo | None:
        try:
            return _action_of(self._request("GET", f"/tools/{slug}"))
        except ConnectorError:
            return None

    def execute(self, slug: str, user_id: str, arguments: dict[str, Any]) -> Any:
        body = {"user_id": user_id, "arguments": arguments}
        data = self._request("POST", f"/tools/execute/{slug}", json=body)
        if data.get("successful") is False:
            raise ConnectorError(str(data.get("error") or "The action did not succeed.")[:MAX_ERROR])
        return data.get("data", data)

    def connect_link(self, toolkit: str, user_id: str, callback_url: str) -> str:
        body = {
            "auth_config_id": self._auth_config(toolkit),
            "user_id": user_id,
            "callback_url": callback_url,
        }
        data = self._request("POST", "/connected_accounts/link", json=body)
        url = str(data.get("redirect_url") or data.get("redirect_uri") or "")
        if not url.startswith("https://"):
            raise ConnectorError("The integration service did not return a sign-in link.")
        return url

    def disconnect(self, connection_id: str) -> None:
        self._request("DELETE", f"/connected_accounts/{connection_id}")

    def _auth_config(self, toolkit: str) -> str:
        """The toolkit's auth config, made on first use with the provider's own managed
        OAuth app, so nobody has to register one per product."""
        found = self._request("GET", "/auth_configs", params={"toolkit_slug": toolkit})
        for item in found.get("items", []):
            if item.get("status") == "ENABLED":
                return str(item["id"])
        body = {"toolkit": {"slug": toolkit}, "auth_config": {"type": "use_composio_managed_auth"}}
        made = self._request("POST", "/auth_configs", json=body)
        return str((made.get("auth_config") or made)["id"])


def configured() -> ConnectorProvider | None:
    """The provider, or None when no key is set (connectors are then simply not offered)."""
    key = getattr(settings, "COMPOSIO_API_KEY", "")
    return ComposioProvider(key) if key else None
