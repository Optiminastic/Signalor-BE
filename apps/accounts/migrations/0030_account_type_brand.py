from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("accounts", "0029_subscription_ladder_plans")]

    operations = [
        migrations.AlterField(
            model_name="accountprofile",
            name="account_type",
            field=models.CharField(
                choices=[("individual", "Individual"), ("brand", "Brand"), ("agency", "Agency")],
                default="individual",
                max_length=20,
            ),
        ),
    ]
