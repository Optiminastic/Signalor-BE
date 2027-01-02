from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("analyzer", "0104_domain_topic"),
    ]

    operations = [
        migrations.AlterField(
            model_name="scheduledanalysis",
            name="frequency",
            field=models.CharField(
                choices=[
                    ("once", "Once"),
                    ("daily", "Daily"),
                    ("weekly", "Weekly"),
                    ("biweekly", "Biweekly"),
                    ("monthly", "Monthly"),
                    ("four_weeks", "Four Weeks"),
                    ("quarterly", "Quarterly"),
                ],
                default="weekly",
                max_length=10,
            ),
        ),
    ]
