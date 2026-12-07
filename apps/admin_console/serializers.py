"""Request schemas (input validation) and the roster row response schema.

Other responses are built field-by-field in the selectors (plain dicts with an
explicit key set), so no ORM model is ever serialized wholesale.
"""

import re
from urllib.parse import urlparse

from rest_framework import serializers

from apps.accounts.models import UsageLimitOverride


class LoginRequestSerializer(serializers.Serializer):
    identifier = serializers.CharField(max_length=254, trim_whitespace=True)
    password = serializers.CharField(max_length=256, trim_whitespace=False)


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


# ── Backlink catalog (vendors and domains added by staff) ───────────────────

_HOST = re.compile(r"^(?=.{4,253}$)([a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")
BACKLINK_CURRENCIES = ("USD", "GBP", "EUR", "INR")


def bare_domain(value: str) -> str:
    """'https://www.Example.com/path' -> 'example.com'. Raises on anything that isn't a hostname."""
    raw = (value or "").strip().lower()
    host = urlparse(raw if "://" in raw else f"https://{raw}").hostname or ""
    if host.startswith("www."):
        host = host[4:]
    if not _HOST.match(host):
        raise serializers.ValidationError("Enter a domain like example.com.")
    return host


class BacklinkDomainRequestSerializer(serializers.Serializer):
    domain = serializers.CharField(max_length=255)
    title = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")
    sku = serializers.RegexField(r"^[A-Za-z0-9._:-]+$", max_length=120, required=False, allow_blank=True, default="")
    link_type = serializers.ChoiceField(choices=("guest_post", "niche_edit", "sponsored", "citation", "other"))
    domain_authority = serializers.IntegerField(min_value=0, max_value=100, required=False, allow_null=True)
    domain_rank = serializers.IntegerField(min_value=0, max_value=1000, required=False, allow_null=True)
    monthly_traffic = serializers.IntegerField(min_value=0, max_value=2_000_000_000, required=False, allow_null=True)
    niche_tags = serializers.ListField(
        child=serializers.RegexField(r"^[a-z0-9][a-z0-9 &-]{0,29}$"), max_length=10, required=False, default=list
    )
    country = serializers.RegexField(r"^[A-Za-z]{2}$", required=False, allow_blank=True, default="")
    language = serializers.RegexField(r"^[a-z]{2,3}$", required=False, default="en")
    do_follow = serializers.BooleanField(default=True)
    wholesale = serializers.DecimalField(max_digits=9, decimal_places=2, min_value=0)
    retail = serializers.DecimalField(max_digits=9, decimal_places=2, min_value=0)
    currency = serializers.ChoiceField(choices=BACKLINK_CURRENCIES, default="USD")
    lead_time_days = serializers.IntegerField(min_value=1, max_value=120, default=7)

    def validate_domain(self, value: str) -> str:
        return bare_domain(value)

    def validate_niche_tags(self, value: list[str]) -> list[str]:
        return list(dict.fromkeys(t.strip() for t in value if t.strip()))

    def validate(self, attrs):
        if attrs["retail"] < attrs["wholesale"]:
            raise serializers.ValidationError({"retail": "must be at least our cost."})
        attrs["country"] = attrs.get("country", "").upper()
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
        if len(value) > 50:
            raise serializers.ValidationError("Add up to 50 domains here; add more from the vendor's page.")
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
    "link_type": "Link type",
    "domain_authority": "DA",
    "domain_rank": "DR",
    "monthly_traffic": "Traffic",
    "niche_tags": "Niches",
    "country": "Country",
    "language": "Language",
    "wholesale": "Our cost",
    "retail": "Customer price",
    "currency": "Currency",
    "lead_time_days": "Delivery days",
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
