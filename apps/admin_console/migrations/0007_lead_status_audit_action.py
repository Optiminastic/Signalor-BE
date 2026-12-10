from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("admin_console", "0006_staff_invites")]

    operations = [
        migrations.AlterField(
            model_name="adminauditlog",
            name="action",
            field=models.CharField(
                choices=[
                    ("login", "Signed in"),
                    ("login_failed", "Failed sign-in"),
                    ("view_user", "Viewed user"),
                    ("override_set", "Set usage limit override"),
                    ("override_removed", "Removed usage limit override"),
                    ("alert_acknowledged", "Acknowledged alert"),
                    ("alerts_checked", "Ran alert checks"),
                    ("run_stopped", "Stopped a stuck analysis"),
                    ("kill_switch_engaged", "Turned on Growth Agent kill switch"),
                    ("kill_switch_released", "Turned off Growth Agent kill switch"),
                    ("run_retried", "Retried a stuck analysis"),
                    ("exported", "Exported data"),
                    ("note_added", "Added staff note"),
                    ("payout_recorded", "Recorded partner payout"),
                    ("staff_invited", "Invited someone to the console"),
                    ("invite_revoked", "Cancelled a console invite"),
                    ("invite_accepted", "Accepted a console invite"),
                    ("access_removed", "Removed console access"),
                    ("lead_status_changed", "Changed a lead's status"),
                ],
                db_index=True,
                max_length=32,
            ),
        ),
    ]
