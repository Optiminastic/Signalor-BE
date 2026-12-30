"""Is this a work email address, as opposed to a personal or throwaway one?

Brand and agency plans need a work email. Anyone may still use a personal address as an
individual. The check is by domain only, so it cannot prove a person works somewhere,
but it keeps free mail out of the plans that ask for a company address.
"""

from __future__ import annotations

from .lead_checks import is_disposable_email

FREE_MAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "yahoo.com",
        "yahoo.in",
        "yahoo.co.in",
        "yahoo.co.uk",
        "ymail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "icloud.com",
        "me.com",
        "mac.com",
        "aol.com",
        "proton.me",
        "protonmail.com",
        "pm.me",
        "zoho.com",
        "gmx.com",
        "gmx.net",
        "mail.com",
        "yandex.com",
        "rediffmail.com",
    }
)


def email_domain(email: str | None) -> str:
    """The lower-cased domain, or an empty string when the address has none."""
    raw = (email or "").strip().lower()
    if raw.count("@") != 1:
        return ""
    return raw.rsplit("@", 1)[1]


def is_work_email(email: str | None) -> bool:
    domain = email_domain(email)
    if not domain or "." not in domain:
        return False
    return domain not in FREE_MAIL_DOMAINS and not is_disposable_email(email or "")
