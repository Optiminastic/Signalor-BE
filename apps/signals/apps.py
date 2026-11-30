from django.apps import AppConfig


class SignalsConfig(AppConfig):
    """Signals: what every action Signalor or the brand took went on to cause.

    See .planning/epics/signals.md. This app reads the action sources that already
    exist in other apps; it owns no tables yet.
    """

    default_auto_field = "django.db.models.BigAutoField"
    name = "apps.signals"
    verbose_name = "Signals"
