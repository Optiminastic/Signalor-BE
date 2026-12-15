"""Create the website login for a Signalor staff viewer account.

    python manage.py create_platform_viewer signalor@optiminastic.com

Website logins live in the website's own database (better-auth), not in Django's,
so this asks the website to create the account through its normal email-and-password
sign-up. The website stores the password the usual way; it never passes through or
stays in the backend. The password is typed at a hidden prompt, never as an argument
(arguments end up in shell history and process lists).

The email must already be listed in ``PLATFORM_VIEWER_EMAILS``: that list, not the
account, is what lets it see every customer's brands (read-only). The website must
also list it in its own ``STAFF_PASSWORD_EMAILS``: password sign-up and sign-in are
refused for every other email.
"""

from __future__ import annotations

import getpass
import json
import urllib.error
import urllib.request

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core.auth.platform_viewer import is_platform_viewer

MIN_PASSWORD_LENGTH = 12
USER_AGENT = "SignalorBackend/1.0 (+https://signalor.ai)"


class Command(BaseCommand):
    help = "Create the website login (email + password) for a platform viewer account."

    def add_arguments(self, parser):
        parser.add_argument("email", help="The staff viewer's email, e.g. signalor@optiminastic.com")
        parser.add_argument("--name", default="Signalor staff", help="Display name for the account.")
        parser.add_argument(
            "--site",
            default="",
            help="The website's address. Defaults to BETTER_AUTH_ISSUER (the site that signs logins).",
        )

    def handle(self, *args, **options):
        email = options["email"].strip().lower()
        if not is_platform_viewer(email):
            raise CommandError(
                f"{email} isn't in PLATFORM_VIEWER_EMAILS. Add it to the server's settings first, "
                "otherwise the account would be an ordinary customer login."
            )
        site = (options["site"] or getattr(settings, "BETTER_AUTH_ISSUER", "")).strip().rstrip("/")
        if not site.startswith(("http://", "https://")):
            raise CommandError("Pass --site, e.g. --site https://signalor.ai (BETTER_AUTH_ISSUER isn't set).")
        password = _ask_password()
        _sign_up(site, email, password, options["name"])
        self.stdout.write(
            self.style.SUCCESS(f"Created the login for {email}. Sign in at {site}/staff-sign-in with it.")
        )


def _ask_password() -> str:
    password = getpass.getpass("Password (hidden): ")
    if len(password) < MIN_PASSWORD_LENGTH:
        raise CommandError(f"Use at least {MIN_PASSWORD_LENGTH} characters.")
    if getpass.getpass("Password again: ") != password:
        raise CommandError("The two passwords don't match. Nothing was created.")
    return password


def _sign_up(site: str, email: str, password: str, name: str) -> None:
    """Create the account through the website's own email-and-password sign-up."""
    body = json.dumps({"email": email, "password": password, "name": name}).encode()
    request = urllib.request.Request(
        f"{site}/api/auth/sign-up/email",
        data=body,
        method="POST",
        # The website accepts sign-ups only from its own address.
        headers={"Content-Type": "application/json", "Origin": site, "User-Agent": USER_AGENT},
    )
    try:
        with urllib.request.urlopen(request, timeout=20):  # noqa: S310 - the site is our own, http(s) only
            return
    except urllib.error.HTTPError as exc:
        raise CommandError(_explain(exc)) from None
    except urllib.error.URLError as exc:
        raise CommandError(f"Couldn't reach {site}: {exc.reason}") from None


def _explain(exc: urllib.error.HTTPError) -> str:
    try:
        message = json.loads(exc.read() or b"{}").get("message", "")
    except ValueError:
        message = ""
    if exc.code == 403:
        return "The website refused a password for this email. Add it to the website's STAFF_PASSWORD_EMAILS."
    if exc.code == 422 or "already exists" in message.lower():
        return "That email already has a login. Sign in with it, or reset its password from the sign-in page."
    return f"The website refused the sign-up ({exc.code}): {message or exc.reason}"
