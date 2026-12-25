import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    """Additive: changes the agent proposes in connected apps, written only after approval."""

    dependencies = [
        ("growth_agent", "0038_custom_routines"),
    ]

    operations = [
        migrations.CreateModel(
            name="AppWrite",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("toolkit", models.CharField(max_length=60)),
                ("action", models.CharField(max_length=120)),
                ("action_name", models.CharField(blank=True, default="", max_length=200)),
                ("arguments", models.JSONField(default=dict)),
                ("summary", models.CharField(max_length=300)),
                ("payload_hash", models.CharField(max_length=64)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("pending", "Waiting for the owner"),
                            ("running", "Approved, being written"),
                            ("done", "Written"),
                            ("failed", "The app refused it"),
                            ("unknown", "Sent, outcome not known"),
                            ("rejected", "Rejected by the owner"),
                        ],
                        default="pending",
                        max_length=10,
                    ),
                ),
                ("result_preview", models.TextField(blank=True, default="")),
                ("error", models.CharField(blank=True, default="", max_length=300)),
                ("decided_by_email", models.EmailField(blank=True, default="", max_length=254)),
                ("decided_at", models.DateTimeField(blank=True, null=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                (
                    "program",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="app_writes",
                        to="growth_agent.growthprogram",
                    ),
                ),
            ],
            options={
                "ordering": ["-id"],
                "indexes": [models.Index(fields=["program", "status"], name="growth_appwrite_status_idx")],
            },
        ),
    ]
