from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("analyzer", "0090_contentdraft_cms_edit_url")]

    operations = [
        migrations.AddField(
            model_name="brandsow",
            name="plan_seeded_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
    ]
