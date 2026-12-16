"""better-auth JWT authentication (JWKS-verified) for the main app API.

The frontend runs better-auth and, with its JWT plugin enabled, sends
``Authorization: Bearer <jwt>``. This class verifies that token against better-auth's
published public keys (its ``/api/auth/jwks`` endpoint) and, on success, attaches a
verified principal to ``request.user`` carrying the caller's email.

Design goals:
- **Non-breaking / dormant.** If ``BETTER_AUTH_JWKS_URL`` is unset, or no Bearer token
  is present, or the token is anything other than a valid better-auth JWT, this returns
  ``None`` — DRF then falls through to the existing (anonymous) behavior. It NEVER raises,
  so wiring it into ``DEFAULT_AUTHENTICATION_CLASSES`` changes nothing until the FE starts
  sending tokens. Enforcement is a separate, explicit step (see ``accounts.identity`` and
  the ``REQUIRE_VERIFIED_IDENTITY`` flag).
- **No shared secret.** Verification uses better-auth's asymmetric public keys (EdDSA by
  default), fetched and cached from the JWKS endpoint via PyJWT's ``PyJWKClient``.
- **Coexists with the Bearer API key.** ``sk_live_`` keys (apps/public_api) are not JWTs;
  a non-JWT bearer simply returns ``None`` here and is handled by that app's own auth.
"""

from __future__ import annotations

import logging

import jwt
from django.conf import settings
from jwt import PyJWKClient
from rest_framework import authentication, exceptions

from core.auth import platform_viewer

logger = logging.getLogger("apps")

# One PyJWKClient per JWKS URL (it caches keys in-process with a lifespan). Lazily
# created so an unconfigured deployment never touches the network.
_jwks_clients: dict[str, PyJWKClient] = {}


class VerifiedUser:
    """A cryptographically verified principal. DRF-authenticated, email-scoped.

    Mirrors public_api.PublicApiUser: DRF needs ``is_authenticated`` truthy, and the real
    authorization key is the verified ``email`` (never a client-supplied value).
    """

    is_authenticated = True
    is_anonymous = False
    is_active = True
    is_staff = False
    is_superuser = False

    def __init__(self, *, email: str, subject: str = "", claims: dict | None = None, viewer: str = ""):
        self.email = (email or "").lower().strip()
        self.subject = subject or ""
        self.claims = claims or {}
        # Set when a platform viewer reads a customer's data: ``email`` is then the
        # customer (so owner scoping applies) and ``viewer`` the staff member reading.
        self.viewer = (viewer or "").lower().strip()
        # DRF UserRateThrottle keys on .pk — give each user their own bucket.
        self.pk = f"user:{self.email}"
        self.id = self.pk

    def __str__(self):
        return f"VerifiedUser({self.email})"


JWKS_USER_AGENT = "SignalorBackend/1.0 (+https://signalor.ai)"


def _client(url: str) -> PyJWKClient:
    client = _jwks_clients.get(url)
    if client is None:
        # lifespan: how long cached keys are trusted before refetch. timeout: bound the
        # network call so a slow better-auth can't hang a request thread.
        # headers: name ourselves. Cloudflare in front of the website answers Python's
        # default "Python-urllib" agent with 403, which made every login fail to verify.
        client = PyJWKClient(
            url, cache_keys=True, lifespan=3600, timeout=5, headers={"User-Agent": JWKS_USER_AGENT}
        )
        _jwks_clients[url] = client
    return client


def _with_and_without_slash(url: str) -> list[str]:
    """``https://x.ai`` and ``https://x.ai/`` name the same site; accept either spelling."""
    base = url.rstrip("/")
    return [base, f"{base}/"]


def _looks_like_jwt(token: str) -> bool:
    # A compact JWS has exactly three dot-separated, non-empty segments. This lets an
    # ``sk_live_`` API key (or any non-JWT bearer) fall through to `None` instead of
    # being treated as a malformed token.
    parts = token.split(".")
    return len(parts) == 3 and all(parts)


class BetterAuthJWTAuthentication(authentication.BaseAuthentication):
    keyword = "bearer"

    def authenticate(self, request):
        jwks_url = getattr(settings, "BETTER_AUTH_JWKS_URL", "") or ""
        if not jwks_url:
            return None  # dormant until configured

        header = authentication.get_authorization_header(request).split()
        if len(header) != 2 or header[0].lower() != self.keyword.encode():
            return None
        token = header[1].decode("utf-8", errors="ignore")
        if not _looks_like_jwt(token):
            return None  # e.g. an sk_live_ API key — not ours to verify

        try:
            signing_key = _client(jwks_url).get_signing_key_from_jwt(token)
            decode_kwargs: dict = {
                "algorithms": getattr(settings, "BETTER_AUTH_JWT_ALGORITHMS", ["EdDSA"]),
                "leeway": 30,  # tolerate minor clock skew
            }
            # Only enforce iss/aud when configured, so setup isn't a chicken-and-egg.
            audience = getattr(settings, "BETTER_AUTH_AUDIENCE", "")
            if audience:
                decode_kwargs["audience"] = _with_and_without_slash(audience)
            claims = jwt.decode(token, signing_key.key, **decode_kwargs)
            issuer = getattr(settings, "BETTER_AUTH_ISSUER", "")
            if issuer and claims.get("iss") not in _with_and_without_slash(issuer):
                raise jwt.InvalidIssuerError("Invalid issuer")
        except Exception as exc:
            # Invalid/expired/unfetchable → not authenticated. Never raise: an invalid
            # token becomes an anonymous request, which the permission layer then handles.
            # Logged at warning with the reason only (never the token), so a setup problem
            # such as a mismatched audience or unreachable keys shows in production logs.
            logger.warning("better-auth JWT verification failed: %s: %s", type(exc).__name__, exc)
            return None

        email_claim = getattr(settings, "BETTER_AUTH_EMAIL_CLAIM", "email")
        email = claims.get(email_claim) or ""
        if not email:
            logger.warning("better-auth JWT verified but has no %r claim", email_claim)
            return None

        owner = platform_viewer.requested_owner(request)
        if owner:
            return (_viewing_as(request, email, owner, claims), token)
        user = VerifiedUser(email=email, subject=str(claims.get("sub", "")), claims=claims)
        return (user, token)


def _viewing_as(request, viewer: str, owner: str, claims: dict) -> VerifiedUser:
    """Read-only access to ``owner``'s data for a platform viewer; refuse anything else."""
    viewer = viewer.strip().lower()
    if not platform_viewer.is_platform_viewer(viewer):
        logger.warning("view-as refused: %s is not a platform viewer", viewer)
        raise exceptions.PermissionDenied("You can't view other accounts.")
    if request.method not in platform_viewer.READ_METHODS:
        logger.warning(
            "view-as write refused: viewer=%s owner=%s %s %s", viewer, owner, request.method, request.path
        )
        raise exceptions.PermissionDenied("Read-only: you're viewing a customer's account.")
    logger.info("view-as read: viewer=%s owner=%s path=%s", viewer, owner, request.path)
    return VerifiedUser(email=owner, subject=str(claims.get("sub", "")), claims=claims, viewer=viewer)
