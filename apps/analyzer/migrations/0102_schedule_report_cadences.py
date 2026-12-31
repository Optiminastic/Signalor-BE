from django.db import migrations, models


class Migration(migrations.Migration):
    """Every 4 weeks and every 90 days join weekly, monthly and once as report cadences.

    Only the allowed values change, so no rows are rewritten.
    """

    dependencies = [
        ("analyzer", "0101_competitor_audit"),
    ]

    operations = [
        migrations.AlterField(
            model_name="scheduledanalysis",
            name="frequency",
            field=models.CharField(
                choices=[
                    ("once", "Once"),
                    ("weekly", "Weekly"),
                    ("monthly", "Monthly"),
                    ("four_weeks", "Four Weeks"),
                    ("quarterly", "Quarterly"),
                ],
                default="weekly",
                max_length=10,
            ),
        ),
    ]
