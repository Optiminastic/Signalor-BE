from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ("organizations", "0011_brandkeyword"),
    ]

    operations = [
        migrations.CreateModel(
            name="KeywordRank",
            fields=[
                ("id", models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name="ID")),
                ("position", models.PositiveSmallIntegerField(blank=True, null=True)),
                ("url", models.CharField(blank=True, default="", max_length=2048)),
                ("title", models.CharField(blank=True, default="", max_length=300)),
                ("checked_at", models.DateTimeField(auto_now_add=True)),
                (
                    "keyword",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.CASCADE,
                        related_name="ranks",
                        to="organizations.brandkeyword",
                    ),
                ),
            ],
            options={
                "ordering": ["-checked_at", "-id"],
                "indexes": [models.Index(fields=["keyword", "-checked_at"], name="keyword_rank_latest_idx")],
            },
        ),
    ]
