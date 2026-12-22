"""Send the "signalor.ai is live" announcement from hello@signalor.ai.

A dry run unless ``--send`` is given. Each person gets their own message (no shared
To or CC line), sent through Resend with the sender set for this campaign only.

    python manage.py send_launch_email --to me@example.com            # dry run
    python manage.py send_launch_email --to me@example.com --send     # real send
    python manage.py send_launch_email --csv leads.csv --suppress out.csv
    python manage.py send_launch_email --csv leads.csv --send --confirm-count 42
"""

from __future__ import annotations

import time
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from apps.accounts import launch_email
from core.email.resend import send

# Resend allows about two requests a second on a default account.
SECONDS_BETWEEN_SENDS = 0.6
# A live send to more people than this must repeat the count the dry run showed.
CONFIRM_ABOVE = 5


class Command(BaseCommand):
    help = "Send the launch announcement from hello@signalor.ai (dry run unless --send)."

    def add_arguments(self, parser):
        parser.add_argument("--to", nargs="+", default=[], metavar="EMAIL", help="Addresses to email.")
        parser.add_argument(
            "--csv", type=Path, help="CSV of addresses: an 'email' column, or the first column."
        )
        parser.add_argument(
            "--suppress", type=Path, help="CSV of addresses that opted out; they are skipped."
        )
        parser.add_argument("--send", action="store_true", help="Really send. Without this nothing is sent.")
        parser.add_argument(
            "--confirm-count",
            type=int,
            default=None,
            help=f"Required with --send for more than {CONFIRM_ABOVE} recipients: the count the dry run showed.",
        )

    def handle(self, *args, **options):
        plan = self._plan(options)
        self._report(plan, live=options["send"])
        if not options["send"]:
            return
        self._check_confirmation(len(plan.valid), options["confirm_count"])
        self._deliver(plan.valid)

    def _plan(self, options) -> launch_email.RecipientPlan:
        addresses = list(options["to"])
        if options["csv"]:
            addresses += launch_email.read_emails(options["csv"])
        suppressed = launch_email.read_emails(options["suppress"]) if options["suppress"] else []
        plan = launch_email.plan_recipients(addresses, suppressed)
        if not plan.valid:
            raise CommandError("No valid recipients. Give --to or --csv with at least one good address.")
        return plan

    def _report(self, plan: launch_email.RecipientPlan, *, live: bool) -> None:
        self.stdout.write("SEND" if live else "DRY RUN (nothing will be sent; add --send to send)")
        self.stdout.write(f"From:    {launch_email.FROM_EMAIL}")
        self.stdout.write(f"Subject: {launch_email.SUBJECT}")
        self.stdout.write(f"{len(plan.valid)} recipient(s):")
        for address in plan.valid:
            self.stdout.write(f"  {address}")
        for label, items in (
            ("skipped, not an email address", plan.invalid),
            ("skipped, opted out", plan.suppressed),
            ("skipped, listed twice", plan.duplicates),
        ):
            if items:
                self.stdout.write(f"{len(items)} {label}: {', '.join(items)}")

    def _check_confirmation(self, count: int, confirmed: int | None) -> None:
        if count > CONFIRM_ABOVE and confirmed != count:
            raise CommandError(
                f"This would email {count} people. Re-run with --confirm-count {count} to confirm."
            )

    def _deliver(self, recipients: list[str]) -> None:
        html, plain = launch_email.render()
        failed: list[str] = []
        for index, address in enumerate(recipients):
            if index:
                time.sleep(SECONDS_BETWEEN_SENDS)
            ok = send(
                address,
                launch_email.SUBJECT,
                html=html,
                plain=plain,
                from_email=launch_email.FROM_EMAIL,
            )
            if not ok:
                failed.append(address)
        self.stdout.write(f"Done: sent {len(recipients) - len(failed)}, failed {len(failed)}.")
        if failed:
            self.stdout.write(f"Failed (not emailed): {', '.join(failed)}")
