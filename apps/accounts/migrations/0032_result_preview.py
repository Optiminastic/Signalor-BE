from urllib.parse import urlparse

import django.utils.timezone
from django.db import migrations, models


def _site(url):
    raw = (url or "").strip()
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    return (parsed.hostname or "").lower().removeprefix("www.")


def start_for_existing_accounts(apps, schema_editor):
    """Accounts that ran an analysis and are not on a plan get their seven days from today."""
    AnalysisRun = apps.get_model("analyzer", "AnalysisRun")
    Subscription = apps.get_model("accounts", "Subscription")
    ResultPreview = apps.get_model("accounts", "ResultPreview")
    on_a_plan = {
        email.lower()
        for email in Subscription.objects.filter(status__in=("active", "trialing")).values_list(
            "email", flat=True
        )
    }
    seen_emails, seen_sites, rows = set(), set(), []
    runs = AnalysisRun.objects.exclude(status="failed").order_by("created_at", "id")
    for url, run_email, owner in runs.values_list("url", "email", "organization__owner_email").iterator():
        email, site = (owner or run_email or "").strip().lower(), _site(url)
        if not email or not site or email in on_a_plan or email in seen_emails or site in seen_sites:
            continue
        seen_emails.add(email)
        seen_sites.add(site)
        rows.append(ResultPreview(email=email, site=site[:255]))
    ResultPreview.objects.bulk_create(rows, batch_size=500, ignore_conflicts=True)


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0031_subscription_brand_max"),
        ("analyzer", "0105_schedule_daily_and_biweekly"),
    ]

    operations = [
        migrations.CreateModel(
            name="ResultPreview",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("email", models.EmailField(max_length=254, unique=True)),
                ("site", models.CharField(max_length=255, unique=True)),
                ("started_at", models.DateTimeField(default=django.utils.timezone.now)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
            ],
        ),
        migrations.RunPython(start_for_existing_accounts, migrations.RunPython.noop),
    ]
