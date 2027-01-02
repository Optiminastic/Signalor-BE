from django.db import migrations, models


class Migration(migrations.Migration):
    """A new choice only: the column and its data do not change."""

    dependencies = [("analyzer", "0105_schedule_daily_and_biweekly")]

    operations = [
        migrations.AlterField(
            model_name="useraction",
            name="status",
            field=models.CharField(
                choices=[
                    ("pending", "Pending"),
                    ("in_progress", "In Progress"),
                    ("awaiting_client", "Awaiting client"),
                    ("completed", "Completed"),
                    ("verified", "Verified (Score Improved)"),
                ],
                default="pending",
                max_length=20,
            ),
        ),
    ]
