# LOCAL ONLY: joins main's backlink migrations (0080-0083) with the content
# studio's (0080-0086). Not for merging; Sahil's content migrations need renumbering.
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("analyzer", "0083_backlink_compare_domain"),
        ("analyzer", "0086_content_page_audit"),
    ]
    operations = []
