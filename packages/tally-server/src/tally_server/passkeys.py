"""WebAuthn ceremonies over the user directory: register a passkey, sign in with one.

Pure functions over `AppContext`, so the HTTP layer, the CLI and the tests share one implementation. py_webauthn does
the cryptography; this module binds each ceremony to a challenge we handed out (single-use, short-lived), to the
invite or user it was issued for, and to the origin in TALLY_PUBLIC_URL. Passkeys are registered as discoverable
(`residentKey: required`) so signing in is usernameless: the browser shows its own account picker.
"""

from __future__ import annotations

import logging
from typing import Any

from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import base64url_to_bytes, bytes_to_base64url, options_to_json_dict, parse_client_data_json
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from .context import AppContext
from .errors import ApiError

log = logging.getLogger("tally.passkeys")

RP_NAME = "tally"
REGISTER = "register"
LOGIN = "login"


def require_enabled(c: AppContext) -> None:
    if not c.settings.passkeys_enabled:
        raise ApiError(
            "passkeys_unavailable", "Passkeys are off on this server: set TALLY_PUBLIC_URL (https) to enable them", 409
        )


def invite_subject(invite: dict) -> str:
    return f"invite:{invite['id']}"


def user_subject(user_id: int) -> str:
    return f"user:{user_id}"


# ------------------------------------------------------------- registration
def registration_options(
    c: AppContext, *, user_name: str, handle: bytes, subject: str, exclude_ids: list[str] | None = None
) -> dict[str, Any]:
    """Options for navigator.credentials.create(), in the JSON shape the browser takes. Remembers the challenge."""
    require_enabled(c)
    opts = generate_registration_options(
        rp_id=c.settings.rp_id,
        rp_name=RP_NAME,
        user_name=user_name,
        user_display_name=user_name,
        user_id=handle,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED, user_verification=UserVerificationRequirement.PREFERRED
        ),
        exclude_credentials=[PublicKeyCredentialDescriptor(id=base64url_to_bytes(x)) for x in exclude_ids or []]
        or None,
    )
    c.users.put_challenge(bytes_to_base64url(opts.challenge), REGISTER, subject)
    return options_to_json_dict(opts)


def _challenge_of(credential: Any) -> bytes:
    try:
        client_data = parse_client_data_json(base64url_to_bytes(credential["response"]["clientDataJSON"]))
    except (KeyError, TypeError, ValueError, WebAuthnException) as e:
        raise ApiError("passkey_rejected", f"malformed credential: {e}", 400) from None
    return client_data.challenge


def _consume(c: AppContext, credential: Any, kind: str, subject: str | None) -> bytes:
    """Take the challenge out of the store, or explain why the attempt is dead."""
    challenge = _challenge_of(credential)
    row = c.users.pop_challenge(bytes_to_base64url(challenge), kind)
    if row is None:
        raise ApiError("passkey_rejected", "this attempt expired or was already used; try again", 400)
    if row["subject"] != subject:
        raise ApiError("passkey_rejected", "this challenge was issued for a different sign-up", 400)
    return challenge


def verify_registration(c: AppContext, credential: Any, *, subject: str):
    """Check a freshly created credential. Returns py_webauthn's VerifiedRegistration (credential_id,
    credential_public_key, sign_count, credential_backed_up, ...)."""
    require_enabled(c)
    challenge = _consume(c, credential, REGISTER, subject)
    try:
        return verify_registration_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=c.settings.rp_id,
            expected_origin=c.settings.origin,
            require_user_verification=False,
        )
    except WebAuthnException as e:
        raise ApiError("passkey_rejected", str(e), 400) from None


def transports_of(credential: Any) -> list[str] | None:
    try:
        t = credential["response"].get("transports")
    except (KeyError, TypeError, AttributeError):
        return None
    return [str(x) for x in t] if isinstance(t, list) and t else None


# ----------------------------------------------------------- authentication
def authentication_options(c: AppContext) -> dict[str, Any]:
    """Options for navigator.credentials.get(): no allow-list, the browser offers every passkey it has for us."""
    require_enabled(c)
    opts = generate_authentication_options(
        rp_id=c.settings.rp_id, user_verification=UserVerificationRequirement.PREFERRED
    )
    c.users.put_challenge(bytes_to_base64url(opts.challenge), LOGIN, None)
    return options_to_json_dict(opts)


def verify_authentication(c: AppContext, credential: Any) -> dict:
    """Check an assertion against the stored passkey. Returns the passkey row (with user_id, user_name)."""
    require_enabled(c)
    challenge = _consume(c, credential, LOGIN, None)
    cred_id = credential.get("id") if isinstance(credential, dict) else None
    row = c.users.passkey_by_credential_id(cred_id or "")
    if row is None:
        raise ApiError("unknown_passkey", "that passkey is not registered here", 401)
    try:
        verified = verify_authentication_response(
            credential=credential,
            expected_challenge=challenge,
            expected_rp_id=c.settings.rp_id,
            expected_origin=c.settings.origin,
            credential_public_key=row["public_key"],
            credential_current_sign_count=row["sign_count"],
            require_user_verification=False,
        )
    except WebAuthnException as e:
        log.warning("passkey %s (%s) rejected: %s", row["id"], row["user_name"], e)
        raise ApiError("passkey_rejected", str(e), 401) from None
    handle = credential.get("response", {}).get("userHandle")
    if handle and base64url_to_bytes(handle) != row["user_handle"]:
        log.warning("passkey %s (%s) presented another user's handle", row["id"], row["user_name"])
        raise ApiError("passkey_rejected", "this passkey belongs to a different account", 401)
    c.users.touch_passkey(row["id"], verified.new_sign_count)
    c.users.touch_user(row["user_id"])
    return row
