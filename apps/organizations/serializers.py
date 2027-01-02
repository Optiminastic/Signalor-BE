from rest_framework import serializers

from apps.accounts.product_allowance import product_allowance

from .models import BrandProfile, Organization


class OrganizationSerializer(serializers.ModelSerializer):
    class Meta:
        model = Organization
        fields = ["id", "name", "slug", "url", "owner_email", "created_at"]
        # owner_email is returned but never writable through this serializer:
        # ownership is assigned at onboarding and must not be reassignable by
        # whoever can reach the edit endpoint (SEC-1a-0).
        read_only_fields = ["id", "slug", "owner_email", "created_at"]


class OrganizationUpdateSerializer(serializers.ModelSerializer):
    """Input for editing a brand. These two fields are the whole allowlist.

    Kept separate from ``OrganizationSerializer`` on purpose: a field added to
    the read shape later must not become editable by accident (SEC-1a).
    """

    class Meta:
        model = Organization
        fields = ["name", "url"]


class BrandProfileSerializer(serializers.ModelSerializer):
    """The 7 content sections are editable (a reviewer can correct copy or facts);
    workflow fields (status/confidence/last_verified_at/source_run/sources) are
    read-only over the API -- status changes only via the review endpoint."""

    product_allowance = serializers.SerializerMethodField()

    class Meta:
        model = BrandProfile
        fields = [
            "status",
            "confidence",
            "last_verified_at",
            "source_run",
            "identity",
            "positioning",
            "audience",
            "voice",
            "canonical_facts",
            "product_allowance",
            "competitors",
            "sources",
            "author",
            "created_at",
            "updated_at",
        ]
        read_only_fields = [
            "status",
            "confidence",
            "last_verified_at",
            "source_run",
            "sources",
            "created_at",
            "updated_at",
        ]

    def get_product_allowance(self, profile) -> dict:
        return product_allowance(profile.organization.owner_email)

    def validate_canonical_facts(self, value):
        """No more products than the owner's plan allows; a longer list saved earlier may stay."""
        if self.instance is None:
            return value
        most = product_allowance(self.instance.organization.owner_email)["max"]
        if most is None:
            return value
        if _product_count(value) > max(most, _product_count(self.instance.canonical_facts)):
            raise serializers.ValidationError(f"Your plan includes {most} products and services.")
        return value

    def validate_author(self, value):
        """{"name", "bio"}: plain text, both optional (an empty name means no author)."""
        if not isinstance(value, dict) or set(value) - {"name", "bio"}:
            raise serializers.ValidationError("Give the author as a name and a short bio.")
        name = " ".join(str(value.get("name") or "").split())
        bio = " ".join(str(value.get("bio") or "").split())
        if len(name) > AUTHOR_NAME_MAX or len(bio) > AUTHOR_BIO_MAX:
            raise serializers.ValidationError(
                f"Keep the name under {AUTHOR_NAME_MAX} and the bio under {AUTHOR_BIO_MAX} characters."
            )
        return {"name": name, "bio": bio} if name else {}


def _product_count(facts) -> int:
    """Products in the profile's facts, whether they have a name, a link or both."""
    if not isinstance(facts, dict):
        return 0
    names, links = facts.get("products"), facts.get("product_links")
    return max(len(x) if isinstance(x, (list, dict)) else 0 for x in (names, links))


AUTHOR_NAME_MAX = 120
AUTHOR_BIO_MAX = 400


class OnboardSerializer(serializers.Serializer):
    name = serializers.CharField(max_length=255)
    url = serializers.URLField(required=False, allow_blank=True, default="")
    email = serializers.EmailField()

    def validate_email(self, value):
        return value.lower().strip()

    def validate_name(self, value):
        cleaned = value.strip()
        if not cleaned:
            raise serializers.ValidationError("Company name cannot be blank.")
        return cleaned

    def validate_url(self, value):
        return value.strip() if value else ""

    def create(self, validated_data):
        return Organization.objects.create(
            name=validated_data["name"],
            url=validated_data["url"],
            owner_email=validated_data["email"],
        )
