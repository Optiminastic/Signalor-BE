from django.db import migrations


class Migration(migrations.Migration):
    """Local only: joins the marketplace branch's 0102/0103 with the report cadence 0102 on main.

    Delete this when the marketplace PR renumbers its own migrations after main's.
    """

    dependencies = [
        ("analyzer", "0103_domain_topic"),
        ("analyzer", "0102_schedule_report_cadences"),
    ]

    operations = []
