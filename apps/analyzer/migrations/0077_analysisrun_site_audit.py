"""Overview data from the Site Audit engine (docs/site-audit/PLAN.md).

Nullable, so it is backward compatible: legacy-pipeline runs keep null, and rolling back
only drops the column.
"""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("analyzer", "0076_merge_20261201_1704"),
    ]

    operations = [
        migrations.AddField(
            model_name="analysisrun",
            name="site_audit",
            field=models.JSONField(blank=True, null=True),
        ),
    ]
