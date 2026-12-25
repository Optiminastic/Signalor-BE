"""Agent runs and routines: what the Growth Agent did on its own, and when it works.

GET   programs/<slug>/runs/?limit=&before=   -> recent runs, newest first (keyset paging on id)
POST  programs/<slug>/runs/ {"routine"}     -> start a routine now (one active run per brand)
GET   programs/<slug>/runs/<id>/            -> one run with every step it took
GET   programs/<slug>/routines/             -> the brand's routines
PATCH programs/<slug>/routines/<key>/ {"enabled", "weekday"} -> switch a routine on or off, or move its day

Owner-only: every lookup goes through the program scoped to the signed-in owner,
so another brand's run id is a 404, never data.
"""

from __future__ import annotations

from django.utils import timezone
from rest_framework import serializers, status
from rest_framework.response import Response

from .models_runs import AgentRoutine, AgentRun, AgentRunStep
from .services.agent.status import agent_status
from .services.runs import routines, scheduler
from .views import GrowthBaseView
from .views_control import _program_or_404

DEFAULT_PAGE = 20
MAX_PAGE = 50
LAST_WEEKDAY = routines.LAST_WEEKDAY


class RunStepSerializer(serializers.ModelSerializer):
    class Meta:
        model = AgentRunStep
        fields = [
            "index",
            "tool",
            "kind",
            "arguments",
            "verdict",
            "failure",
            "result_preview",
            "duration_ms",
            "created_at",
        ]
        read_only_fields = fields


class RunSerializer(serializers.ModelSerializer):
    routine_title = serializers.SerializerMethodField()

    def get_routine_title(self, run: AgentRun) -> str:
        spec = routines.spec_for(run.routine_key)
        if spec is not None:
            return spec.title
        # A routine the owner made: its name is on the row (or gone, if they deleted it).
        return run.routine.title if run.routine_id and run.routine.title else "Your routine"

    class Meta:
        model = AgentRun
        fields = [
            "id",
            "routine_key",
            "routine_title",
            "trigger",
            "status",
            "stop_reason",
            "summary",
            "steps",
            "cost_usd",
            "changed_task_ids",
            "error",
            "created_at",
            "started_at",
            "finished_at",
        ]
        read_only_fields = fields


class RunDetailSerializer(RunSerializer):
    step_rows = RunStepSerializer(many=True, read_only=True)

    class Meta(RunSerializer.Meta):
        fields = [*RunSerializer.Meta.fields, "step_rows"]
        read_only_fields = fields


class RoutineSerializer(serializers.ModelSerializer):
    title = serializers.SerializerMethodField()
    custom = serializers.SerializerMethodField()

    def get_title(self, routine: AgentRoutine) -> str:
        spec = routines.spec_of(routine)
        return spec.title if spec else routine.key

    def get_custom(self, routine: AgentRoutine) -> bool:
        return routines.is_custom(routine.key)

    class Meta:
        model = AgentRoutine
        fields = ["key", "title", "enabled", "weekday", "last_run_on", "custom", "instruction", "can_plan"]
        read_only_fields = fields


class StartRunSerializer(serializers.Serializer):
    # Checked against this brand's routines when the run starts: a key may be the owner's own.
    routine = serializers.CharField(max_length=40)


class NewRoutineSerializer(serializers.Serializer):
    title = serializers.CharField(max_length=routines.TITLE_CHARS)
    instruction = serializers.CharField(max_length=routines.INSTRUCTION_CHARS)
    weekday = serializers.IntegerField(min_value=0, max_value=LAST_WEEKDAY)
    can_plan = serializers.BooleanField(default=False)


class RoutineUpdateSerializer(serializers.Serializer):
    enabled = serializers.BooleanField(required=False)
    weekday = serializers.IntegerField(required=False, min_value=0, max_value=LAST_WEEKDAY)


def _page(request) -> tuple[int, int | None]:
    try:
        limit = min(MAX_PAGE, max(1, int(request.query_params.get("limit", DEFAULT_PAGE))))
        before = request.query_params.get("before")
        return limit, int(before) if before else None
    except ValueError:
        return DEFAULT_PAGE, None


class RunListView(GrowthBaseView):
    admin_writes = True  # part of running the agent, which an agency admin may do

    def get(self, request, org_slug: str):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        limit, before = _page(request)
        runs = program.runs.select_related("routine").order_by("-id")
        if before is not None:
            runs = runs.filter(id__lt=before)
        page = list(runs[: limit + 1])
        next_before = page[limit - 1].id if len(page) > limit else None
        return Response({"runs": RunSerializer(page[:limit], many=True).data, "next_before": next_before})

    def post(self, request, org_slug: str):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        payload = StartRunSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        try:
            run = scheduler.start_manual(
                program, payload.validated_data["routine"], request.user.email, timezone.now()
            )
        except scheduler.RunError as exc:
            return Response({"detail": str(exc), "code": "run_not_started"}, status=status.HTTP_409_CONFLICT)
        return Response({"run": RunSerializer(run).data}, status=status.HTTP_202_ACCEPTED)


class RunDetailView(GrowthBaseView):
    def get(self, request, org_slug: str, run_id: int):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        run = program.runs.select_related("routine").prefetch_related("step_rows").filter(pk=run_id).first()
        if run is None:
            return Response({"detail": "Run not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response({"run": RunDetailSerializer(run).data})


class RoutineListView(GrowthBaseView):
    admin_writes = True  # part of running the agent, which an agency admin may do

    def get(self, request, org_slug: str):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        return Response({"routines": RoutineSerializer(routines.ensure_routines(program), many=True).data})

    def post(self, request, org_slug: str):
        """A routine in the owner's own words. What it may do is fixed in code, not taken from the text."""
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        payload = NewRoutineSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        new = routines.NewRoutine(**payload.validated_data, email=request.user.email)
        try:
            routine = routines.create_custom(program, new)
        except routines.RoutineRejected as exc:
            return Response({"detail": str(exc)}, status=status.HTTP_400_BAD_REQUEST)
        return Response({"routine": RoutineSerializer(routine).data}, status=status.HTTP_201_CREATED)


class RoutineDetailView(GrowthBaseView):
    admin_writes = True  # part of running the agent, which an agency admin may do

    def patch(self, request, org_slug: str, key: str):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        routine = next((r for r in routines.ensure_routines(program) if r.key == key), None)
        if routine is None:
            return Response({"detail": "Routine not found."}, status=status.HTTP_404_NOT_FOUND)
        payload = RoutineUpdateSerializer(data=request.data)
        payload.is_valid(raise_exception=True)
        for field, value in payload.validated_data.items():
            setattr(routine, field, value)
        routine.save()
        return Response({"routine": RoutineSerializer(routine).data})

    def delete(self, request, org_slug: str, key: str):
        program, missing = _program_or_404(request, org_slug)
        if missing:
            return missing
        if not routines.is_custom(key):
            detail = "Built-in routines can be switched off, not deleted."
            return Response({"detail": detail}, status=status.HTTP_400_BAD_REQUEST)
        if not routines.delete_custom(program, key):
            return Response({"detail": "Routine not found."}, status=status.HTTP_404_NOT_FOUND)
        return Response(status=status.HTTP_204_NO_CONTENT)


class AgentStatusView(GrowthBaseView):
    """GET programs/<slug>/agent-status/ -> connected tools and the agent's tool count (composer line)."""

    def get(self, request, org_slug: str):
        program, missing = _program_or_404(request, org_slug)
        return missing or Response(agent_status(program))
