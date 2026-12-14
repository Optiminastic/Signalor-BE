# LOCAL ONLY: joins three admin 0008 migrations from separate branches.
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("admin_console", "0008_credits_adjusted_action"),
        ("admin_console", "0008_phone_revealed_audit_action"),
        ("admin_console", "0008_vendor_work_requests"),
    ]
    operations = []
