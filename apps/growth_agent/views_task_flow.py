"""A task's flow for the Calendar.

GET programs/<slug>/tasks/<id>/flow/ -> its stage, whether the agent is working on it
now, the draft's history and the agent's log for it.

Owner-only: the task must belong to the signed-in owner's program, else 404.
"""

from __future__ import annotations

from rest_framework import status
from rest_framework.response import Response

from .models import GrowthTask
from .serializers import AgentActionLogSerializer, GrowthTaskSerializer
from .services.execution.task_flow import flow, queued_ids
from .views import GrowthBaseView
from .views_control import _program_or_404


class TaskFlowView(GrowthBaseView):
    def get(self, request, org_slug: str, task_id: int):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        task = (
            GrowthTask.objects.prefetch_related(
                "actions__versions", "actions__decisions", "actions__execution_events"
            )
            .filter(pk=task_id, cycle__program=program)
            .first()
        )
        if task is None:
            return Response({"detail": "Task not found."}, status=status.HTTP_404_NOT_FOUND)
        data = flow(task)
        data["log"] = AgentActionLogSerializer(data["log"], many=True).data
        data["task"] = GrowthTaskSerializer(task, context={"queued": queued_ids([task.id])}).data
        return Response(data)
