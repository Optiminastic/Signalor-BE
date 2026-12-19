from django.db import migrations, models


class Migration(migrations.Migration):
    """Agency brand quota. Every existing row starts at one brand by design."""

    dependencies = [
        ('accounts', '0025_deletion_code'),
    ]

    operations = [
        migrations.AddField(
            model_name='subscription',
            name='brand_quota',
            field=models.PositiveIntegerField(default=1),
        ),
    ]
