"""Join the competitor-choice migration (main) with the content studio branch (0088).

Both leaves grew from 0083_backlink_compare_domain; Django refuses to migrate with two
leaves, so this empty migration makes the history a single line again.
"""

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("analyzer", "0084_competitor_choice"),
        ("analyzer", "0088_merge_local_sahil_latest"),
    ]
    operations = []
