"""Agent memory: the notes the Growth Agent keeps about a brand, for the owner to see and edit.

GET    programs/<slug>/memories/          -> every saved note, oldest first
POST   programs/<slug>/memories/ {"text"} -> add a note (the owner's own words)
DELETE programs/<slug>/memories/<id>/     -> delete a note

Owner-only: every lookup goes through the program scoped to the signed-in owner,
so another brand's memory id is a 404, never data.
"""

from __future__ import annotations

from rest_framework import serializers, status
from rest_framework.response import Response

from .models_memory import MEMORY_TEXT_CHARS, AgentMemory
from .services.memory import store
from .views import GrowthBaseView
from .views_control import _program_or_404


class MemorySerializer(serializers.ModelSerializer):
    class Meta:
        model = AgentMemory
        fields = ["id", "text", "source", "created_at"]
        read_only_fields = fields


class AddMemorySerializer(serializers.Serializer):
    text = serializers.CharField(max_length=MEMORY_TEXT_CHARS, trim_whitespace=True)


def _payload(program) -> dict:
    return {
        "memories": MemorySerializer(store.list_for(program), many=True).data,
        "limit": store.MAX_MEMORIES,
    }


class MemoryListView(GrowthBaseView):
    admin_writes = True  # part of running the agent, which an agency admin may do

    def get(self, request, org_slug: str):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        return Response(_payload(program))

    def post(self, request, org_slug: str):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        payload = AddMemorySerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            store.add(program, payload.validated_data["text"], AgentMemory.Source.OWNER)
        except store.MemoryRejected as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response(_payload(program), status=status.HTTP_201_CREATED)


class MemoryDetailView(GrowthBaseView):
    admin_writes = True  # part of running the agent, which an agency admin may do

    def delete(self, request, org_slug: str, memory_id: int):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        if not store.remove(program, memory_id):
            return Response({"detail": "Note not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)
