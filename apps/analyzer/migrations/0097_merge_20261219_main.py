# Joins main's backlink-order migration with the content studio branch. No schema change.

from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("analyzer", "0092_backlinkorder_vendor_send_started_at"),
        ("analyzer", "0096_merge_20261217_1436"),
    ]

    operations = []
