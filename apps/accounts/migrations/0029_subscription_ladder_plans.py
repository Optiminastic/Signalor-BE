from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0028_subscription_free_grant_site")]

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
                    ("agency_basic", "Agency Basic"),
                    ("agency_plus", "Agency Plus"),
                ],
                default="starter",
                max_length=20,
            ),
        ),
    ]
