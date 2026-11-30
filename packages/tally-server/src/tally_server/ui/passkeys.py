"""The four JSON endpoints `passkeys.js` talks to: options + verify, for registration and for signing in.

Registration is either for an invite (the link the operator handed out; creates the user) or, when a user is already
signed in, for adding another passkey to their own account. No auth dependency on the router: an invitee has nothing
yet, and the login endpoints are how one gets a session in the first place.
"""

from __future__ import annotations

import sqlite3
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from webauthn.helpers import bytes_to_base64url

from .. import passkeys
from ..auth import resolve, set_session_cookie
from ..context import AppContext, instance_ctx
from ..errors import ApiError

router = APIRouter(prefix="/webauthn", include_in_schema=False)

INVITE_PROBLEMS = {
    "unknown": ("invite_invalid", "This invite link is not valid.", 404),
    "used": ("invite_used", "This invite has already been used.", 410),
    "revoked": ("invite_revoked", "This invite was cancelled.", 410),
    "expired": ("invite_expired", "This invite has expired; ask for a new one.", 410),
}


def live_invite(c: AppContext, raw: str) -> dict:
    """The invite row for a URL token, or the ApiError that explains why it is no good."""
    row, state = c.users.invite_by_token(raw)
    if state == "ok":
        return row
    code, message, status = INVITE_PROBLEMS[state]
    raise ApiError(code, message, status)


def _signed_in_user(request: Request, c: AppContext) -> dict:
    p = resolve(request)
    if p is None or p.user_id is None:
        raise ApiError("unauthorized", "sign in with a passkey first, or open an invite link", 401)
    user = c.users.get_user(p.user_id)
    if user is None:
        raise ApiError("unauthorized", "this account no longer exists", 401)
    return user


class RegisterOptions(BaseModel):
    invite: str | None = None


class RegisterVerify(BaseModel):
    invite: str | None = None
    name: str = Field(default="", max_length=200)
    credential: dict[str, Any]


class LoginVerify(BaseModel):
    credential: dict[str, Any]


@router.post("/register/options")
def register_options(body: RegisterOptions, request: Request, c: AppContext = Depends(instance_ctx)):
    passkeys.require_enabled(c)
    if body.invite:
        inv = live_invite(c, body.invite)
        return passkeys.registration_options(
            c, user_name=inv["name"], handle=inv["handle"], subject=passkeys.invite_subject(inv)
        )
    user = _signed_in_user(request, c)
    return passkeys.registration_options(
        c,
        user_name=user["name"],
        handle=user["handle"],
        subject=passkeys.user_subject(user["id"]),
        exclude_ids=[k["credential_id"] for k in c.users.passkeys_for(user["id"])],
    )


@router.post("/register/verify")
def register_verify(body: RegisterVerify, request: Request, c: AppContext = Depends(instance_ctx)):
    passkeys.require_enabled(c)
    if body.invite:
        inv = live_invite(c, body.invite)
        verified = passkeys.verify_registration(c, body.credential, subject=passkeys.invite_subject(inv))
        try:
            with c.db.transaction():
                user = c.users.accept_invite(inv)
                _store(c, user["id"], body, verified)
        except sqlite3.IntegrityError:  # the same invite accepted twice at once, or a name that appeared meanwhile
            raise ApiError("conflict", "that invite was just used; ask for a new one", 409) from None
        resp = JSONResponse({"ok": True, "redirect": "/", "name": user["name"]})
        set_session_cookie(resp, c.users.create_session(user["id"]), c.settings)
        return resp
    user = _signed_in_user(request, c)
    verified = passkeys.verify_registration(c, body.credential, subject=passkeys.user_subject(user["id"]))
    _store(c, user["id"], body, verified)
    return {"ok": True, "redirect": "/settings", "name": user["name"]}


def _store(c: AppContext, user_id: int, body: RegisterVerify, verified) -> None:
    c.users.add_passkey(
        user_id,
        credential_id=bytes_to_base64url(verified.credential_id),
        public_key=verified.credential_public_key,
        sign_count=verified.sign_count,
        name=body.name,
        transports=passkeys.transports_of(body.credential),
        backed_up=verified.credential_backed_up,
    )


@router.post("/login/options")
def login_options(c: AppContext = Depends(instance_ctx)):
    return passkeys.authentication_options(c)


@router.post("/login/verify")
def login_verify(body: LoginVerify, c: AppContext = Depends(instance_ctx)):
    row = passkeys.verify_authentication(c, body.credential)
    resp = JSONResponse({"ok": True, "redirect": "/", "name": row["user_name"]})
    set_session_cookie(resp, c.users.create_session(row["user_id"]), c.settings)
    return resp
