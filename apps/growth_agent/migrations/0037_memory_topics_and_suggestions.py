from django.db import migrations, models


class Migration(migrations.Migration):
    """Additive: existing notes become kept notes under "preferences"."""

    dependencies = [
        ("growth_agent", "0036_agent_memory"),
    ]

    operations = [
        migrations.AddField(
            model_name="agentmemory",
            name="topic",
            field=models.CharField(
                choices=[
                    ("identity", "Identity"),
                    ("facts", "Verified facts"),
                    ("positioning", "Positioning"),
                    ("audience", "Audience"),
                    ("voice", "Voice"),
                    ("competitors", "Competitors"),
                    ("preferences", "Preferences"),
                ],
                default="preferences",
                max_length=12,
            ),
        ),
        migrations.AddField(
            model_name="agentmemory",
            name="status",
            field=models.CharField(
                choices=[
                    ("accepted", "Kept: the agent follows it"),
                    ("suggested", "Waiting for the owner to accept or dismiss"),
                ],
                default="accepted",
                max_length=10,
            ),
        ),
        migrations.AddField(
            model_name="agentmemory",
            name="evidence",
            field=models.CharField(blank=True, default="", max_length=300),
        ),
        migrations.AlterField(
            model_name="agentmemory",
            name="source",
            field=models.CharField(
                choices=[
                    ("chat", "Saved by the agent from a chat"),
                    ("owner", "Added by the owner"),
                    ("feedback", "Learned from a draft the owner rejected"),
                ],
                default="chat",
                max_length=10,
            ),
        ),
    ]
