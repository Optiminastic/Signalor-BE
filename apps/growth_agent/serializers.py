from rest_framework import serializers

from apps.organizations.models import Organization

from .models import (
    AgentActionLog,
    AgentConversation,
    AgentMessage,
    GrowthCycle,
    GrowthProgram,
    GrowthTask,
    PositioningReport,
    WeeklySnapshot,
)
from .serializers_control import TaskActionSummarySerializer
from .services.activity import category_of
from .services.control import actions
from .services.execution.publishers.resolver import connected_platform
from .services.outreach.channel import gmail_integration


class BrandSerializer(serializers.ModelSerializer):
    has_program = serializers.SerializerMethodField()

    class Meta:
        model = Organization
        fields = ["slug", "name", "url", "has_program"]

    def get_has_program(self, org: Organization) -> bool:
        return hasattr(org, "growth_program")


class GrowthProgramSerializer(serializers.ModelSerializer):
    brand = BrandSerializer(source="organization", read_only=True)
    publishing_platform = serializers.SerializerMethodField()
    gmail_sender = serializers.SerializerMethodField()

    def get_publishing_platform(self, program: GrowthProgram) -> str | None:
        return connected_platform(program.organization)

    def get_gmail_sender(self, program: GrowthProgram) -> str | None:
        integration = gmail_integration(program.organization)
        return integration.metadata.get("email") if integration else None

    class Meta:
        model = GrowthProgram
        fields = [
            "brand",
            "status",
            "publishing_platform",
            "gmail_sender",
            "channel_modes",
            "uplift_target_points",
            "kill_switch",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class AnalysisRunStatusSerializer(serializers.Serializer):
    slug = serializers.CharField()
    status = serializers.CharField()
    progress = serializers.IntegerField()
    error_message = serializers.CharField()
    created_at = serializers.DateTimeField()


class OnboardBrandSerializer(serializers.Serializer):
    url = serializers.CharField(max_length=2048)


class CreateProgramSerializer(serializers.Serializer):
    org_slug = serializers.CharField(max_length=32)


class PositioningReportSerializer(serializers.ModelSerializer):
    analysis_slug = serializers.CharField(source="analysis_run.slug", default=None, read_only=True)

    class Meta:
        model = PositioningReport
        fields = [
            "id",
            "status",
            "analysis_slug",
            "headline",
            "share_of_voice",
            "citation_gaps",
            "lost_prompts",
            "entity_gaps",
            "context_gaps",
            "error_message",
            "created_at",
        ]
        read_only_fields = fields


class GrowthTaskSerializer(serializers.ModelSerializer):
    # Additive: the task's draft action, when it has one. ``status`` keeps its
    # existing values; the precise approval state lives here.
    action = serializers.SerializerMethodField()
    # True while the agent is busy on it right now (drafting, queued to draft, or sending).
    working = serializers.SerializerMethodField()

    def get_action(self, task: GrowthTask) -> dict | None:
        action = actions.latest_action(task)
        return TaskActionSummarySerializer(action).data if action else None

    def get_working(self, task: GrowthTask) -> bool:
        from .services.execution.task_flow import is_working  # noqa: PLC0415  (avoids an import cycle)

        action = actions.latest_action(task)
        queued = task.id in self.context.get("queued", set())
        waiting = bool((task.result_payload or {}).get("waiting_for"))
        return is_working(task.status, action.state if action else "", queued, waiting=waiting)

    class Meta:
        model = GrowthTask
        fields = [
            "id",
            "week",
            "scheduled_for",
            "channel",
            "tactic",
            "title",
            "rationale",
            "target",
            "target_url",
            "impact_score",
            "effort",
            "working",
            "status",
            "evidence_url",
            "attempts",
            "result_payload",
            "action",
        ]
        read_only_fields = fields


class GrowthCycleSerializer(serializers.ModelSerializer):
    tasks = serializers.SerializerMethodField()

    def get_tasks(self, cycle: GrowthCycle) -> list:
        # One query for every task's actions, instead of one per task.
        from .services.execution.task_flow import queued_ids  # noqa: PLC0415  (avoids an import cycle)

        tasks = list(cycle.tasks.prefetch_related("actions__current_version"))
        queued = queued_ids([t.id for t in tasks])
        return GrowthTaskSerializer(tasks, many=True, context={"queued": queued}).data

    class Meta:
        model = GrowthCycle
        fields = [
            "id",
            "status",
            "starts_on",
            "ends_on",
            "baseline_share_of_voice",
            "target_share_of_voice",
            "tasks",
        ]
        read_only_fields = fields


class UpdateTaskSerializer(serializers.Serializer):
    # ``done`` is accepted only for the owner's own to-dos (checked in ``set_task_status``).
    status = serializers.ChoiceField(
        choices=[GrowthTask.Status.PLANNED, GrowthTask.Status.SKIPPED, GrowthTask.Status.DONE]
    )


class WeeklySnapshotSerializer(serializers.ModelSerializer):
    class Meta:
        model = WeeklySnapshot
        fields = [
            "id",
            "week",
            "kind",
            "status",
            "share_of_voice",
            "engines",
            "rivals",
            "answers_checked",
            "delta_vs_baseline",
            "delta_vs_previous",
            "closed_gaps",
            "wins",
            "error_message",
            "started_at",
            "completed_at",
        ]
        read_only_fields = fields


class AgentActionLogSerializer(serializers.ModelSerializer):
    task_title = serializers.CharField(source="task.title", default="", read_only=True)
    category = serializers.SerializerMethodField()

    class Meta:
        model = AgentActionLog
        fields = ["id", "channel", "action", "outcome", "task_title", "detail", "category", "created_at"]
        read_only_fields = fields

    def get_category(self, row: AgentActionLog) -> str:
        return category_of(row.channel, row.action)


class AgentMessageSerializer(serializers.ModelSerializer):
    # How long a finished reply took ("Thought for 14s"); null while pending and for the owner's messages.
    duration_ms = serializers.SerializerMethodField()

    def get_duration_ms(self, message: AgentMessage) -> int | None:
        finished = message.status != AgentMessage.Status.PENDING
        if message.role != AgentMessage.Role.ASSISTANT or not finished:
            return None
        return max(0, int((message.updated_at - message.created_at).total_seconds() * 1000))

    class Meta:
        model = AgentMessage
        fields = ["id", "role", "status", "content", "tool_trace", "duration_ms", "created_at"]
        read_only_fields = fields


class AgentConversationSerializer(serializers.ModelSerializer):
    id = serializers.CharField(source="public_id", read_only=True)

    class Meta:
        model = AgentConversation
        fields = ["id", "title", "article_id", "updated_at"]
        read_only_fields = fields


class PostMessageSerializer(serializers.Serializer):
    message = serializers.CharField(max_length=4000, trim_whitespace=True)
    # The composer's toggles: a stronger model ("Think") and web search ("Search").
    think = serializers.BooleanField(required=False, default=False)
    search = serializers.BooleanField(required=False, default=False)
    # Where the chat was opened from: a dashboard page name and the id open on it.
    # Both are hints from the browser; the view keeps them only if they match a known page.
    page = serializers.CharField(required=False, allow_blank=True, max_length=40, default="")
    item = serializers.IntegerField(required=False, allow_null=True, min_value=1, default=None)
