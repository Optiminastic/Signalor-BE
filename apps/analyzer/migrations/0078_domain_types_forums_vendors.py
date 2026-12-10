"""Domain analysis types: Forums & Q&A split out of Social media, and Unclassified replaced
by Competitors & vendors, Marketplaces & reviews, and Documentation & tools.

Stored labels win over the rules, so the ones these types change are cleared and recomputed
on the next read: every rules label (rules run again instantly), and the model's Social and
Unclassified labels (the model classifies those domains again, in the background).
"""

from django.db import migrations, models

NEW_CHOICES = [
    ("brand", "Brand"),
    ("blogs", "Blogs & personal sites"),
    ("news", "News / media"),
    ("social", "Social media"),
    ("encyclopedia", "Encyclopedia"),
    ("education", "Education"),
    ("forums", "Forums & Q&A"),
    ("vendors", "Competitors & vendors"),
    ("marketplaces", "Marketplaces & reviews"),
    ("docs", "Documentation & tools"),
]


def clear_changed_labels(apps, schema_editor):
    DomainCategory = apps.get_model("analyzer", "DomainCategory")
    DomainCategory.objects.filter(source="rules").delete()
    DomainCategory.objects.filter(source="model", category__in=["social", "unclassified"]).delete()


class Migration(migrations.Migration):
    dependencies = [("analyzer", "0077_analysisrun_site_audit")]

    operations = [
        migrations.RunPython(clear_changed_labels, migrations.RunPython.noop),
        migrations.AlterField(
            model_name="domaincategory",
            name="category",
            field=models.CharField(choices=NEW_CHOICES, max_length=20),
        ),
    ]
