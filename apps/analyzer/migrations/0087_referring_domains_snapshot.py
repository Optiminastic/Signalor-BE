import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("analyzer", "0086_content_page_audit"),
        ("organizations", "0010_brandprofile_author"),
    ]

    operations = [
        migrations.CreateModel(
            name="ReferringDomainsSnapshot",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("domain", models.CharField(max_length=255)),
                ("summary", models.JSONField(default=dict)),
                ("domains", models.JSONField(default=list)),
                ("synced_at", models.DateTimeField(auto_now=True)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                (
                    "organization",
                    models.OneToOneField(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="referring_domains",
                        to="organizations.organization",
                    ),
                ),
            ],
        ),
    ]
