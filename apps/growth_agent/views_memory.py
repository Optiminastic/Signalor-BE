"""Agent memory: the notes the Growth Agent keeps about a brand, for the owner to see and edit.

GET    programs/<slug>/memories/                  -> kept notes (oldest first) and suggestions
POST   programs/<slug>/memories/ {"text", "topic"} -> add a note (the owner's own words)
POST   programs/<slug>/memories/<id>/accept/      -> keep a suggested note
DELETE programs/<slug>/memories/<id>/             -> delete a note, or dismiss a suggestion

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
        fields = ["id", "text", "source", "topic", "evidence", "created_at"]
        read_only_fields = fields


class AddMemorySerializer(serializers.Serializer):
    text = serializers.CharField(max_length=MEMORY_TEXT_CHARS, trim_whitespace=True)
    topic = serializers.ChoiceField(choices=AgentMemory.Topic.choices, default=AgentMemory.Topic.PREFERENCES)


def _payload(program) -> dict:
    return {
        "memories": MemorySerializer(store.list_for(program), many=True).data,
        "suggestions": MemorySerializer(store.suggestions(program), many=True).data,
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
            data = payload.validated_data
            store.add(program, data["text"], AgentMemory.Source.OWNER, data["topic"])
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


class MemoryAcceptView(GrowthBaseView):
    admin_writes = True  # part of running the agent, which an agency admin may do

    def post(self, request, org_slug: str, memory_id: int):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        try:
            kept = store.accept(program, memory_id)
        except store.MemoryRejected as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        if kept is None:
            return Response({"detail": "Note not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(_payload(program))
