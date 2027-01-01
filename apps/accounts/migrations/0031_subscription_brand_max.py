from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0030_account_type_brand"),
    ]

    operations = [
        migrations.AlterField(
            model_name="subscription",
            name="plan",
            field=models.CharField(
                choices=[
                    ("starter", "Self-Serve Brand"),
                    ("agency", "Agency Starter"),
                    ("pro", "Managed Growth Brand"),
                    ("business", "Max"),
                    ("basic", "Basic"),
                    ("plus", "Plus"),
                    ("max", "Max"),
                    ("brand_max", "Brand Max"),
                    ("agency_basic", "Agency Basic"),
                    ("agency_plus", "Agency Plus"),
                ],
                default="starter",
                max_length=20,
            ),
        ),
    ]
