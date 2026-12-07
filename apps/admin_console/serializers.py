"""Request schemas (input validation) and the roster row response schema.

Other responses are built field-by-field in the selectors (plain dicts with an
explicit key set), so no ORM model is ever serialized wholesale.
"""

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
