"""Errors shared by the content publishers (WordPress posts, Shopify articles).

``PublishFailed``: the platform answered and refused; nothing was created, so
trying again is safe. ``PublishUncertain``: the request may have reached the
platform but no answer came back, so the post may or may not exist. Callers
must check the platform before trying again, never retry blindly.
Messages are safe to store and show to the customer.
"""

from __future__ import annotations

import requests


class PublishFailed(Exception):
    pass


class AccessRefused(PublishFailed):
    """The platform turned the key or connection down (HTTP 401/403)."""


class PublishUncertain(Exception):
    pass


def send(method, url: str, **kwargs) -> requests.Response:
    """One request; a timeout or dropped connection after sending is uncertain, not failed."""
    try:
        return method(url, timeout=kwargs.pop("timeout", 25), **kwargs)
    except requests.ConnectionError as exc:
        # Connection refused before sending is a clean failure; a reset mid-request is not.
        if "Max retries exceeded" in str(exc) and "NewConnectionError" in str(exc):
            raise PublishFailed("Couldn't reach the site. Check it's online and try again.") from exc
        raise PublishUncertain(
            "The site stopped answering mid-request. Check it before trying again."
        ) from exc
    except requests.Timeout as exc:
        raise PublishUncertain("The site took too long to answer. Check it before trying again.") from exc
    except requests.RequestException as exc:
        raise PublishFailed("Couldn't send the request to the site.") from exc


def refused(platform: str, resp: requests.Response) -> PublishFailed:
    """A refusal, with the platform's own message when it gives one (never the raw body)."""
    message = ""
    try:
        data = resp.json()
        message = str(data.get("message") or data.get("errors") or data.get("error") or "")[:200]
    except ValueError:
        pass
    if resp.status_code in (401, 403):
        return AccessRefused(
            f"{platform} refused the connection. Reconnect it in Integrations and try again."
        )
    suffix = f": {message}" if message else ""
    return PublishFailed(f"{platform} refused the post (HTTP {resp.status_code}){suffix}")
