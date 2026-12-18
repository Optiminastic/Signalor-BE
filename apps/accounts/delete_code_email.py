"""The HTML for the email that carries a deletion code.

Table-based and inline-styled, in the same look as the sign-in code email (the
frontend's ``lib/otp-email-html.ts``). Email clients run no JavaScript, so there is
no copy button: the code box is ``user-select: all`` so one tap or a double-click
selects all of it, and plain wording lets phones offer autofill.
"""

from __future__ import annotations

import re
from html import escape

BRAND_COLOR = "#e04a3d"
SANS = "Helvetica,Arial,sans-serif"
_CODE = re.compile(r"^\d{4,8}$")


def _code_box(code: str) -> str:
    return (
        '<div style="background:#fafafa;border:1px solid #e5e5e5;border-radius:10px;padding:18px 12px;'
        "font-family:'SFMono-Regular',Menlo,Consolas,monospace;font-size:36px;font-weight:700;"
        'letter-spacing:10px;color:#111111;text-align:center;user-select:all;-webkit-user-select:all;">'
        f"{code}</div>"
    )


def _intro(what: str, minutes: int) -> str:
    return (
        '<p style="margin:0;font-size:18px;font-weight:700;color:#111111;letter-spacing:-0.2px;">'
        f'signalor<span style="color:{BRAND_COLOR};">.ai</span></p>'
        '<h1 style="margin:16px 0 0;font-size:22px;line-height:1.3;color:#111111;">Your deletion code</h1>'
        '<p style="margin:10px 0 0;font-size:15px;line-height:1.6;color:#555555;">'
        f"Enter this code to delete {what}. It expires in {minutes} minutes and works once.</p>"
    )


def _warning() -> str:
    return (
        '<p style="margin:0;padding:12px 14px;background:#fdf1f0;border:1px solid #f3c9c5;'
        'border-radius:8px;font-size:13px;line-height:1.5;color:#a3281d;">'
        "Deleting is permanent. It removes the data and cannot be undone.</p>"
    )


def _security_note() -> str:
    return (
        '<p style="margin:0;font-size:13px;line-height:1.6;color:#777777;">'
        "If you didn't ask to delete anything, ignore this email and secure your account: "
        "someone may have access to it. signalor.ai will never ask you for this code by phone or chat.</p>"
    )


def delete_code_email_html(code: str, what: str, minutes: int) -> str:
    """The email body. ``what`` finishes "to delete ...", e.g. "your account"; it can hold
    a brand name someone chose, so it is escaped. The code is digits only."""
    if not _CODE.match(code):
        raise ValueError("The code must be 4 to 8 digits.")
    what = escape(what)
    return f"""<!DOCTYPE html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <meta name="color-scheme" content="light">
    <title>Your signalor.ai deletion code</title>
  </head>
  <body style="margin:0;padding:0;background:#f5f5f5;">
    <div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent;">
      Your signalor.ai code to delete {what} is {code}. It expires in {minutes} minutes.
    </div>
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:#f5f5f5;">
      <tr><td align="center" style="padding:32px 16px;">
        <table role="presentation" width="480" cellpadding="0" cellspacing="0" border="0"
          style="max-width:480px;width:100%;background:#ffffff;border:1px solid #e5e5e5;border-radius:12px;">
          <tr><td style="padding:32px 36px 0;font-family:{SANS};">{_intro(what, minutes)}</td></tr>
          <tr><td align="center" style="padding:24px 36px 0;">{_code_box(code)}</td></tr>
          <tr><td style="padding:12px 36px 0;font-family:{SANS};">
            <p style="margin:0;font-size:12px;color:#999999;text-align:center;">Tap and hold the code to copy it</p>
          </td></tr>
          <tr><td style="padding:20px 36px 0;font-family:{SANS};">{_warning()}</td></tr>
          <tr><td style="padding:16px 36px 32px;font-family:{SANS};">{_security_note()}</td></tr>
        </table>
      </td></tr>
    </table>
  </body>
</html>"""
