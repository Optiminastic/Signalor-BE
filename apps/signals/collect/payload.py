"""The strict shape of what the script sends. Anything else is refused."""

from __future__ import annotations

import json
from typing import Literal
from urllib.parse import urlparse
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

MAX_BODY_BYTES = 16 * 1024
MAX_EVENTS = 20
MAX_URL = 2048
MAX_SECONDS = 24 * 3600
MAX_VALUE = 1_000_000
MAX_ORDER_ID = 64


class Event(BaseModel):
    model_config = ConfigDict(extra="ignore")

    id: UUID
    type: Literal["pageview", "engage", "conversion"]
    url: str = Field(default="", max_length=MAX_URL)
    referrer: str = Field(default="", max_length=MAX_URL)
    # For an engage event: the id of the pageview it measures.
    pv: UUID | None = None
    seconds: int = Field(default=0, ge=0, le=MAX_SECONDS)
    scroll: int = Field(default=0, ge=0, le=100)
    w: int = Field(default=0, ge=0, le=20000)
    # Conversion events: what happened, and for how much.
    name: Literal["cart", "checkout", "purchase"] | None = None
    value: float = Field(default=0, ge=0, le=MAX_VALUE)
    currency: str = Field(default="", pattern=r"^([A-Za-z]{3})?$")
    order: str = Field(default="", max_length=MAX_ORDER_ID)

    @model_validator(mode="after")
    def _conversion_needs_a_name(self) -> Event:
        if self.type == "conversion" and self.name is None:
            raise ValueError("a conversion needs a name")
        return self

    @field_validator("url", "referrer")
    @classmethod
    def _http_only(cls, value: str) -> str:
        if value and urlparse(value).scheme not in ("http", "https"):
            raise ValueError("must be an http(s) URL")
        return value


class Batch(BaseModel):
    model_config = ConfigDict(extra="ignore")

    site: str = Field(min_length=4, max_length=40)
    events: list[Event] = Field(min_length=1, max_length=MAX_EVENTS)


class BadPayload(ValueError):
    pass


def parse_batch(body: bytes) -> Batch:
    """Validate a raw body (sendBeacon sends it as text/plain JSON)."""
    if len(body) > MAX_BODY_BYTES:
        raise BadPayload("body too large")
    try:
        return Batch.model_validate(json.loads(body))
    except (ValueError, ValidationError) as exc:
        raise BadPayload("invalid payload") from exc
