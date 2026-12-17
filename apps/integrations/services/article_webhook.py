"""Send Content articles to the owner's own webhook (a custom site, Zapier, Make, a
headless CMS).

Each request is JSON, signed so the receiver can check it came from Signalor:
``X-Signalor-Signature: t=<unix time>,v1=<hex HMAC-SHA256 of "<t>.<body>" with the
secret>``. ``article_id`` stays the same across sends of one article and
``delivery_id`` is unique per send, so a receiver can update rather than duplicate
and ignore a repeat. A 2xx answer is success; it may return JSON
``{"id": ..., "url": ..., "edit_url": ...}`` to record where the post is.

The caller checks the address is public and passes an HTTP session that refuses
private addresses; redirects are not followed.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time

import requests

from .publish_errors import refused, send

USER_AGENT = "Signalor-Webhook/1"


def signature(secret: str, timestamp: int, body: bytes) -> str:
    mac = hmac.new(secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256).hexdigest()
    return f"t={timestamp},v1={mac}"


def post(http: requests.Session, url: str, secret: str, payload: dict) -> dict:
    """POST the signed payload; returns the receiver's JSON (or {}). Raises PublishFailed / PublishUncertain."""
    body = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
    headers = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        "X-Signalor-Event": str(payload.get("event", "")),
        "X-Signalor-Signature": signature(secret, int(time.time()), body),
    }
    resp = send(http.post, url, headers=headers, data=body, allow_redirects=False, timeout=20)
    if not 200 <= resp.status_code < 300:
        raise refused("Your webhook", resp)
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def ping(http: requests.Session, url: str, secret: str) -> None:
    """A signed test request when connecting; the address must answer 2xx."""
    post(http, url, secret, {"event": "ping"})
