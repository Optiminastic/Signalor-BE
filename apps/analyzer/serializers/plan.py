"""Request shapes for the Plan tab's write endpoints."""

from rest_framework import serializers

from ..models import PlanDeliverable

# Rows one request may add: a big import file, never an unbounded one.
MAX_DELIVERABLES_PER_REQUEST = 200


class NewDeliverableSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=255, trim_whitespace=True)
    pillar = serializers.ChoiceField(choices=PlanDeliverable.Pillar.choices)
    owner = serializers.ChoiceField(choices=PlanDeliverable.Owner.choices)
    # Already handed to the client (an imported row with a shared date).
    shared_at = serializers.DateTimeField(required=False, allow_null=True, default=None)


class CreateDeliverablesSerializer(serializers.Serializer):
    deliverables = NewDeliverableSerializer(
        many=True, allow_empty=False, max_length=MAX_DELIVERABLES_PER_REQUEST
    )
