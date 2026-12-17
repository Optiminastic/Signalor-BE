from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("analyzer", "0089_merge_competitor_choice_and_content")]

    operations = [
        migrations.AddField(
            model_name="contentdraft",
            name="cms_edit_url",
            field=models.URLField(blank=True, default="", max_length=500),
        ),
    ]
