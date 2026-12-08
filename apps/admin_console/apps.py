from django.apps import AppConfig


class AdminConsoleConfig(AppConfig):
    """Internal staff console API: monitoring users, usage, credits and billing.

    Read-mostly. Every caller is a Django staff user authenticated with a
    console token; every write and every per-user read is audit-logged.
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.admin_console"
    label = "admin_console"
    verbose_name = "Admin console"
