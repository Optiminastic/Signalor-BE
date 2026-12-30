"""Console team: who has access, invitations, and removing access.

Rules (all enforced here, never only in the UI):

* Only admins (``is_superuser``) can invite, cancel invites or remove access.
* An invite is single-use, expires (``ADMIN_CONSOLE_INVITE_TTL_DAYS``) and is
  stored as a SHA-256 of its token. The plain link exists only in the invite
  response and the email.
* Someone who already has console access can't be invited; nobody can remove
  their own access, and the last active admin can't be removed.
* Accepting creates a staff account with a password that passes Django's
  validators. If the email belongs to someone whose access was removed, their
  account is restored instead (same username, new password, invited role). Removing access clears ``is_staff``, which revokes every console
  token for that account at once (see ``tokens.resolve_token``).
"""

from __future__ import annotations

import hashlib
import logging
import secrets
from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model, password_validation
from django.contrib.auth.validators import UnicodeUsernameValidator
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.mail import send_mail
from django.db import IntegrityError, transaction
from django.utils import timezone

from shared.exceptions import ForbiddenError, NotFoundError, ValidationError

from ..models import StaffInvite

logger = logging.getLogger("apps")

USERNAME_MAX = 150


class InviteInvalid(NotFoundError):
    default_detail = "This invite link is not valid. Ask an admin for a new one."


@dataclass(frozen=True)
class CreatedInvite:
    invite: StaffInvite
    link: str
    emailed: bool


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def is_admin(user) -> bool:
    return bool(user is not None and user.is_active and user.is_staff and user.is_superuser)


def require_admin(user) -> None:
    if not is_admin(user):
        raise ForbiddenError("Only admins can manage console access.")


def invite_status(invite: StaffInvite, now=None) -> str:
    now = now or timezone.now()
    if invite.accepted_at:
        return "accepted"
    if invite.revoked_at:
        return "revoked"
    if invite.expires_at <= now:
        return "expired"
    return "pending"


def overview() -> dict:
    users = (
        get_user_model().objects.filter(is_staff=True).order_by("-is_active", "-is_superuser", "date_joined")
    )
    now = timezone.now()
    invites = StaffInvite.objects.filter(accepted_at__isnull=True, revoked_at__isnull=True)
    return {
        "members": [
            {
                "id": u.pk,
                "username": u.get_username(),
                "email": u.email,
                "name": f"{u.first_name} {u.last_name}".strip(),
                "role": "admin" if u.is_superuser else "staff",
                "active": u.is_active,
                "joined_at": u.date_joined,
                "last_login_at": u.last_login,
            }
            for u in users
        ],
        "invites": [
            {
                "id": i.pk,
                "email": i.email,
                "role": i.role,
                "invited_by": i.invited_by,
                "created_at": i.created_at,
                "expires_at": i.expires_at,
                "status": invite_status(i, now),
            }
            for i in invites.order_by("-created_at")[:100]
        ],
        "invite_ttl_days": settings.ADMIN_CONSOLE_INVITE_TTL_DAYS,
    }


def create_invite(actor, email: str, role: str) -> CreatedInvite:
    require_admin(actor)
    email = (email or "").strip().lower()
    if role not in StaffInvite.Role.values:
        raise ValidationError("Choose a role: staff or admin.")
    if get_user_model().objects.filter(email__iexact=email, is_staff=True).exists():
        raise ValidationError("That person already has console access.")
    token = secrets.token_urlsafe(32)
    now = timezone.now()
    with transaction.atomic():
        # A fresh invite replaces any open one for the same person.
        StaffInvite.objects.filter(email=email, accepted_at__isnull=True, revoked_at__isnull=True).update(
            revoked_at=now, revoked_by=actor.email
        )
        invite = StaffInvite.objects.create(
            email=email,
            role=role,
            token_hash=_hash(token),
            invited_by=actor.email or actor.get_username(),
            expires_at=now + timedelta(days=settings.ADMIN_CONSOLE_INVITE_TTL_DAYS),
        )
    link = f"{settings.ADMIN_CONSOLE_URL}/invite/{token}"
    return CreatedInvite(invite, link, _email_invite(invite, link))


def _email_invite(invite: StaffInvite, link: str) -> bool:
    try:
        send_mail(
            "You're invited to the signalor.ai admin console",
            (
                f"{invite.invited_by} invited you to the signalor.ai admin console as "
                f"{invite.get_role_display().lower()}.\n\n"
                f"Set up your account here (the link works once and expires on "
                f"{invite.expires_at:%d %b %Y}):\n{link}\n\n"
                "If you weren't expecting this, ignore this email."
            ),
            None,
            [invite.email],
        )
        return True
    except Exception:  # noqa: BLE001 - the inviter still gets the link to share
        logger.warning("Console invite email failed for invite %s", invite.pk, exc_info=True)
        return False


def revoke_invite(actor, invite_id: int) -> StaffInvite:
    require_admin(actor)
    invite = StaffInvite.objects.filter(pk=invite_id).first()
    if invite is None or invite_status(invite) != "pending":
        raise InviteInvalid("That invite is no longer open.")
    invite.revoked_at = timezone.now()
    invite.revoked_by = actor.email
    invite.save(update_fields=["revoked_at", "revoked_by", "updated_at"])
    return invite


def open_invite(token: str) -> StaffInvite:
    """The pending invite for this token, or ``InviteInvalid``."""
    if not token or len(token) > 200:
        raise InviteInvalid(InviteInvalid.default_detail)
    invite = StaffInvite.objects.filter(token_hash=_hash(token)).first()
    if invite is None:
        raise InviteInvalid(InviteInvalid.default_detail)
    state = invite_status(invite)
    if state == "expired":
        raise InviteInvalid("This invite has expired. Ask an admin for a new one.")
    if state != "pending":
        raise InviteInvalid("This invite has already been used or cancelled.")
    return invite


def returning_account(invite: StaffInvite):
    """The removed account this invite would restore, if any."""
    return get_user_model().objects.filter(email__iexact=invite.email, is_staff=False).first()


def accept_invite(token: str, *, username: str, password: str, name: str = ""):
    User = get_user_model()
    username = (username or "").strip()
    name = (name or "").strip()[:150]
    with transaction.atomic():
        invite = open_invite(token)
        # Lock the row so two tabs can't both accept the same invite.
        invite = StaffInvite.objects.select_for_update().get(pk=invite.pk)
        if invite_status(invite) != "pending":
            raise InviteInvalid("This invite has already been used or cancelled.")
        if User.objects.filter(email__iexact=invite.email, is_staff=True).exists():
            raise ValidationError("That person already has console access.")
        user = returning_account(invite)
        if user is None:
            if not username or len(username) > USERNAME_MAX:
                raise ValidationError("Choose a username.")
            try:
                UnicodeUsernameValidator()(username)
            except DjangoValidationError as exc:
                raise ValidationError("Usernames can use letters, numbers and @ . + - _ only.") from exc
            if User.objects.filter(username__iexact=username).exists():
                raise ValidationError("That username is taken.")
            user = User(username=username, email=invite.email)
        first, _, last = name.partition(" ")
        if name:
            user.first_name, user.last_name = first[:30], last[:30]
        user.is_staff = True
        user.is_superuser = invite.role == StaffInvite.Role.ADMIN
        user.is_active = True
        try:
            password_validation.validate_password(password, user)
        except DjangoValidationError as exc:
            raise ValidationError(" ".join(exc.messages)) from exc
        user.set_password(password)
        try:
            user.save()
        except IntegrityError as exc:
            raise ValidationError("That username is taken.") from exc
        invite.accepted_at = timezone.now()
        invite.save(update_fields=["accepted_at", "updated_at"])
    return user, invite


def remove_access(actor, user_id: int):
    require_admin(actor)
    User = get_user_model()
    user = User.objects.filter(pk=user_id, is_staff=True).first()
    if user is None:
        raise NotFoundError("No staff member with that id.")
    if user.pk == actor.pk:
        raise ValidationError("You can't remove your own access.")
    if (
        user.is_superuser
        and not User.objects.filter(is_superuser=True, is_staff=True, is_active=True)
        .exclude(pk=user.pk)
        .exists()
    ):
        raise ValidationError("You can't remove the last admin.")
    user.is_staff = False
    user.is_superuser = False
    user.save(update_fields=["is_staff", "is_superuser"])
    return user
