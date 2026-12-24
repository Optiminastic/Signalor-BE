"""Domain analysis types: the user's twelve source types, plus Competitors & Vendors for
ordinary company sites (which none of the twelve covers).

Stored labels were chosen from the old list, so all are cleared. This table is only a cache:
each site is labelled again, from the new list, the next time a brand's page reads it."""

from django.db import migrations, models

NEW_CHOICES = [
    ("brand", "Brand (Owned)"),
    ("reviews", "Review Platforms"),
    ("marketplaces", "Marketplaces & App Stores"),
    ("directories", "Directories & Listings"),
    ("news", "Editorial, News & Trade Media"),
    ("research", "Analyst, Research & Benchmark Sites"),
    ("social", "Social Media"),
    ("forums", "Community & Q&A Forums"),
    ("video", "Video & Streaming Platforms"),
    ("blogs", "Independent Blogs & Listicles"),
    ("docs", "Documentation, APIs & Dev Hubs"),
    ("institutional", "Institutional, Edu, Gov & Reference"),
    ("vendors", "Competitors & Vendors"),
]


def clear_labels(apps, schema_editor):
    apps.get_model("analyzer", "DomainCategory").objects.all().delete()


class Migration(migrations.Migration):
    dependencies = [("analyzer", "0097_merge_20261219_main")]

    operations = [
        migrations.RunPython(clear_labels, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="domaincategory",
            name="category",
            field=models.CharField(choices=NEW_CHOICES, max_length=20),
        ),
    ]
