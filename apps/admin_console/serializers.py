"""Request schemas (input validation) and the roster row response schema.

Other responses are built field-by-field in the selectors (plain dicts with an
explicit key set), so no ORM model is ever serialized wholesale.
"""

import re
from urllib.parse import urlparse

from rest_framework import serializers

from apps.accounts.models import UsageLimitOverride

from .backlink_fields import DOMAIN_CURRENCIES, DOMAIN_TYPES, LINK_RELS


class LoginRequestSerializer(serializers.Serializer):
    identifier = serializers.CharField(max_length=254, trim_whitespace=True)
    password = serializers.CharField(max_length=256, trim_whitespace=False)


class GoogleLoginRequestSerializer(serializers.Serializer):
    credential = serializers.CharField(max_length=4096, trim_whitespace=True)


class OverrideRequestSerializer(serializers.Serializer):
    limit_key = serializers.ChoiceField(choices=UsageLimitOverride.LimitKey.choices)
    value = serializers.FloatField()
    reason = serializers.CharField(max_length=500)
    expires_at = serializers.DateTimeField(required=False, allow_null=True)


class UserRowSerializer(serializers.Serializer):
    email = serializers.EmailField()
    name = serializers.CharField()
    signed_up_at = serializers.DateTimeField(allow_null=True)
    last_active_at = serializers.DateTimeField(allow_null=True)
    email_verified = serializers.BooleanField(allow_null=True)
    account_type = serializers.CharField()
    agency_name = serializers.CharField()
    is_internal = serializers.BooleanField()
    is_free_email = serializers.BooleanField()
    plan = serializers.CharField()
    plan_label = serializers.CharField()
    subscription_status = serializers.CharField()
    current_period_end = serializers.DateTimeField(allow_null=True)
    brands = serializers.IntegerField()
    analyses_30d = serializers.IntegerField()
    llm_spend_30d = serializers.FloatField()
    ai_budget_usd = serializers.FloatField(allow_null=True)
    ai_budget_pct = serializers.FloatField(allow_null=True)
    near_limit = serializers.BooleanField()
    overrides = serializers.ListField(child=serializers.CharField())
    deletion = serializers.SerializerMethodField()

    def get_deletion(self, row) -> dict | None:
        """Set while the account is being deleted, or when that just failed."""
        return self.context.get("deletions", {}).get(row.email)


# ── Backlink catalog (vendors and domains added by staff) ───────────────────

_HOST = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
MAX_DOMAINS_PER_REQUEST = 1000  # matches the bulk import cap


def bare_domain(value: str) -> str:
    """'https://www.Example.com/path' -> 'example.com'. Raises on anything that isn't a hostname."""
    raw = (value or "").strip().lower()
    host = urlparse(raw if "://" in raw else f"https://{raw}").hostname or ""
    if host.startswith("www."):
        host = host[4:]
    if not _HOST.match(host):
        raise serializers.ValidationError("Enter a domain like example.com.")
    return host


def _required(message: str) -> dict:
    return {"required": message, "null": message, "blank": message}


SPAM_UNKNOWN = {"na", "n/a", "n.a.", "-", "unknown", "none"}


class SpamScoreField(serializers.Field):
    """Spam score 0-100, or "N/A" (and NA, -, unknown) for not known, which is saved as null."""

    # null (the import preview handing back an N/A row) means not known too; an empty
    # string from the form is still "required".

    def to_internal_value(self, data):
        if data is None or (isinstance(data, str) and data.strip().lower() in SPAM_UNKNOWN):
            return None
        if isinstance(data, str) and not data.strip():
            self.fail("required")
        try:
            value = int(str(data).strip())
        except (TypeError, ValueError):
            raise serializers.ValidationError("Enter a number from 0 to 100, or N/A if unknown.") from None
        if not 0 <= value <= 100:
            raise serializers.ValidationError("Enter a number from 0 to 100, or N/A if unknown.")
        return value

    def to_representation(self, value):
        return value


class BacklinkDomainRequestSerializer(serializers.Serializer):
    domain = serializers.CharField(max_length=255)
    title = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    sku = serializers.RegexField(
        r"^[A-Za-z0-9._:-]+$", max_length=120, required=False, allow_blank=True, default=""
    )
    # Placement (guest post, niche edit...): what customers filter on. Not asked for; new domains are guest posts.
    link_type = serializers.ChoiceField(
        choices=("guest_post", "niche_edit", "sponsored", "citation", "other"), default="guest_post"
    )
    # "Link type" in the console: the link's rel attribute.
    link_rel = serializers.ChoiceField(
        choices=tuple(LINK_RELS), error_messages=_required("Choose Follow, NoFollow, Sponsored or UGC.")
    )
    domain_type = serializers.ChoiceField(
        choices=tuple(DOMAIN_TYPES), error_messages=_required("Choose one.")
    )
    # A number, or N/A when the vendor doesn't know it (stored as null); never left empty.
    spam_score = SpamScoreField(
        allow_null=True, error_messages=_required("Enter a number from 0 to 100, or N/A if unknown.")
    )
    domain_authority = serializers.IntegerField(
        min_value=0, max_value=100, error_messages=_required("Enter a number from 0 to 100.")
    )
    domain_rank = serializers.IntegerField(
        min_value=0, max_value=100, error_messages=_required("Enter a number from 0 to 100.")
    )
    monthly_traffic = serializers.IntegerField(
        min_value=0,
        max_value=2_000_000_000,
        error_messages=_required("Enter monthly organic visitors, e.g. 12000."),
    )
    niche_tags = serializers.ListField(
        child=serializers.RegexField(r"^[a-z0-9][a-z0-9 &-]{0,29}$"),
        max_length=10,
        allow_empty=False,
        error_messages={
            **_required("Add at least one niche, e.g. real estate."),
            "empty": "Add at least one niche, e.g. real estate.",
        },
    )
    country = serializers.RegexField(r"^[A-Za-z]{2}$", required=False, allow_blank=True, default="")
    language = serializers.RegexField(r"^[a-z]{2,3}$", required=False, default="en")
    wholesale = serializers.DecimalField(max_digits=9, decimal_places=2, min_value=0)
    # No customer price field: it's always our cost plus the commission (backlink_catalog.customer_price).
    currency = serializers.ChoiceField(choices=DOMAIN_CURRENCIES, default="USD")
    lead_time_days = serializers.IntegerField(min_value=1, max_value=120, default=7)

    def validate_domain(self, value: str) -> str:
        return bare_domain(value)

    def validate_niche_tags(self, value: list[str]) -> list[str]:
        tags = list(dict.fromkeys(t.strip() for t in value if t.strip()))
        if not tags:
            raise serializers.ValidationError("Add at least one niche, e.g. real estate.")
        return tags

    def validate(self, attrs):
        attrs["country"] = attrs.get("country", "").upper()
        attrs["do_follow"] = attrs["link_rel"] == "follow"
        return attrs


class BacklinkVendorRequestSerializer(serializers.Serializer):
    display_name = serializers.CharField(max_length=120, min_length=2)
    homepage_url = serializers.URLField(max_length=500, required=False, allow_blank=True, default="")
    notes = serializers.CharField(max_length=2000, required=False, allow_blank=True, default="")
    domains = BacklinkDomainRequestSerializer(many=True, required=False, default=list)

    def validate_homepage_url(self, value: str) -> str:
        if value and not value.lower().startswith(("https://", "http://")):
            raise serializers.ValidationError("Use an http(s) address.")
        return value

    def validate_domains(self, value: list[dict]) -> list[dict]:
        if len(value) > MAX_DOMAINS_PER_REQUEST:
            raise serializers.ValidationError(f"Add up to {MAX_DOMAINS_PER_REQUEST} domains at a time.")
        seen = set()
        for row in value:
            key = (row["domain"], row["link_type"])
            if key in seen:
                raise serializers.ValidationError(f"{row['domain']} ({row['link_type']}) is listed twice.")
            seen.add(key)
        return value


FIELD_LABELS = {
    "display_name": "Vendor name",
    "homepage_url": "Website",
    "domain": "Domain",
    "sku": "Listing ID",
    "link_type": "Placement",
    "link_rel": "Link type",
    "domain_type": "Domain type",
    "spam_score": "Spam score",
    "domain_authority": "DA",
    "domain_rank": "DR",
    "monthly_traffic": "Organic traffic",
    "niche_tags": "Niches",
    "country": "Country",
    "language": "Language",
    "wholesale": "Our cost",
    "currency": "Currency",
    "lead_time_days": "Delivery days",
    "file": "File",
}


def first_error(errors, prefix: str = "") -> str:
    """One readable line from DRF's nested error payload, naming the field
    (and the domain row, for the vendor form): 'Domain 2 · Our cost: ...'."""
    if isinstance(errors, dict):
        for key, value in errors.items():
            if key == "domains" and isinstance(value, list) and any(isinstance(v, dict) and v for v in value):
                for i, row in enumerate(value, start=1):
                    if row:
                        return first_error(row, f"Domain {i} · ")
            label = "" if key == "non_field_errors" else f"{FIELD_LABELS.get(key, key)}: "
            return first_error(value, f"{prefix}{label}")
    if isinstance(errors, (list, tuple)):
        for item in errors:
            if item:
                return first_error(item, prefix)
    return f"{prefix}{errors}"


class BacklinkBulkDomainsRequestSerializer(serializers.Serializer):
    """Rows from a previewed import. Each row is validated again here."""

    domains = serializers.ListField(
        child=serializers.DictField(), min_length=1, max_length=MAX_DOMAINS_PER_REQUEST
    )


class BacklinkImportRequestSerializer(serializers.Serializer):
    file = serializers.FileField()
    currency = serializers.ChoiceField(choices=DOMAIN_CURRENCIES, default="USD")
    lead_time_days = serializers.IntegerField(min_value=1, max_value=120, default=7)
