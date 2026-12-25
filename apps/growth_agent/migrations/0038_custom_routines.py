from django.db import migrations, models


class Migration(migrations.Migration):
    """Additive: routines the owner makes. Built-in routines keep the new fields empty."""

    dependencies = [
        ("growth_agent", "0037_memory_topics_and_suggestions"),
    ]

    operations = [
        migrations.AddField(
            model_name="agentroutine",
            name="title",
            field=models.CharField(blank=True, default="", max_length=80),
        ),
        migrations.AddField(
            model_name="agentroutine",
            name="instruction",
            field=models.TextField(blank=True, default=""),
        ),
        migrations.AddField(
            model_name="agentroutine",
            name="can_plan",
            field=models.BooleanField(default=False),
        ),
        migrations.AddField(
            model_name="agentroutine",
            name="created_by_email",
            field=models.EmailField(blank=True, default="", max_length=254),
        ),
    ]
