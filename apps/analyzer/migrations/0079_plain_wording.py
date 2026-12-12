from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("analyzer", "0078_domain_types_forums_vendors"),
    ]

    operations = [
        migrations.CreateModel(
            name="PlainWording",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("finding_code", models.CharField(max_length=80, unique=True)),
                ("label", models.CharField(max_length=255)),
                ("why", models.TextField()),
                ("steps", models.JSONField(default=list)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
    ]
