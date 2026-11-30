"""People pages: the invite landing page (public), Settings for a signed-in person, People for the operator.

The forms are htmx: each POST re-renders the section it belongs to (`partials/passkeys.html`, `partials/tokens.html`,
`partials/people.html`), with any error inline at 200 like the rest of the UI.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import HTMLResponse

from ..auth import resolve
from ..context import AppContext, navigation_ctx
from ..errors import ApiError
from .passkeys import live_invite
from .routes import LoginRequired, UiAuthed, UiOperator, _render

public = APIRouter(include_in_schema=False)
router = APIRouter(include_in_schema=False, dependencies=[UiAuthed])
operator = APIRouter(include_in_schema=False, dependencies=[UiOperator])

INVITE_TITLES = {
    "invite_invalid": "This link isn't valid",
    "invite_used": "This invite was already used",
    "invite_revoked": "This invite was cancelled",
    "invite_expired": "This invite has expired",
    "passkeys_unavailable": "Passkeys are off on this server",
}


# ------------------------------------------------------------------- invite
@public.get("/invite/{token}", response_class=HTMLResponse)
def invite_page(token: str, request: Request, c: AppContext = Depends(navigation_ctx)):
    try:
        if not c.settings.passkeys_enabled:
            raise ApiError(
                "passkeys_unavailable",
                "Whoever runs this tally needs to set TALLY_PUBLIC_URL to an https address before invites can be"
                " accepted.",
                409,
            )
        inv = live_invite(c, token)
    except ApiError as e:
        return _render(
            request,
            c,
            "invite.html",
            status=e.status,
            authed=False,  # the invite page is the public layout even for someone already signed in
            problem=e.code,
            title=INVITE_TITLES.get(e.code, "Something is wrong with this link"),
            explanation=e.message,
        )
    return _render(
        request,
        c,
        "invite.html",
        authed=False,
        problem=None,
        name=inv["name"],
        token=token,
        expires=inv["expires_at"][:10],
    )


# ----------------------------------------------------------------- settings
def _me(request: Request, c: AppContext) -> dict:
    """The signed-in person's row. The shared key is not a person: it has no passkeys or tokens to manage."""
    p = resolve(request)
    if p is None:
        raise LoginRequired()
    if p.user_id is None:
        raise ApiError("no_user", "The shared API key has no passkeys or tokens of its own.", 409)
    user = c.users.get_user(p.user_id)
    if user is None:
        raise LoginRequired()
    return user


def _passkeys(request: Request, c: AppContext, user: dict, error: str | None = None) -> HTMLResponse:
    return _render(request, c, "partials/passkeys.html", keys=c.users.passkeys_for(user["id"]), error=error)


def _tokens(request: Request, c: AppContext, user: dict, new_token: str | None = None, error: str | None = None):
    return _render(
        request, c, "partials/tokens.html", tokens=c.users.api_tokens_for(user["id"]), new_token=new_token, error=error
    )


@router.get("/settings", response_class=HTMLResponse)
def settings_page(request: Request, c: AppContext = Depends(navigation_ctx)):
    p = resolve(request)
    if p is not None and p.is_operator:
        return _render(request, c, "settings.html", active="settings", user=None, keys=[], tokens=[], new_token=None)
    user = _me(request, c)
    return _render(
        request,
        c,
        "settings.html",
        active="settings",
        user=user,
        keys=c.users.passkeys_for(user["id"]),
        tokens=c.users.api_tokens_for(user["id"]),
        new_token=None,
        error=None,
    )


@router.post("/settings/passkeys/{passkey_id}/rename", response_class=HTMLResponse)
def rename_passkey(passkey_id: int, request: Request, name: str = Form(""), c: AppContext = Depends(navigation_ctx)):
    user = _me(request, c)
    try:
        ok = c.users.rename_passkey(user["id"], passkey_id, name)
    except ApiError as e:
        return _passkeys(request, c, user, e.message)
    return _passkeys(request, c, user, None if ok else "That passkey is not yours or no longer exists.")


@router.post("/settings/passkeys/{passkey_id}/remove", response_class=HTMLResponse)
def remove_passkey(passkey_id: int, request: Request, c: AppContext = Depends(navigation_ctx)):
    user = _me(request, c)
    try:
        ok = c.users.remove_passkey(user["id"], passkey_id)
    except ApiError as e:
        return _passkeys(request, c, user, e.message)
    return _passkeys(request, c, user, None if ok else "That passkey is not yours or no longer exists.")


@router.post("/settings/tokens", response_class=HTMLResponse)
def create_token(request: Request, name: str = Form(""), c: AppContext = Depends(navigation_ctx)):
    user = _me(request, c)
    try:
        _, raw = c.users.create_api_token(user["id"], name)
    except ApiError as e:
        return _tokens(request, c, user, error=e.message)
    return _tokens(request, c, user, new_token=raw)


@router.post("/settings/tokens/{token_id}/revoke", response_class=HTMLResponse)
def revoke_token(token_id: int, request: Request, c: AppContext = Depends(navigation_ctx)):
    user = _me(request, c)
    ok = c.users.revoke_api_token(user["id"], token_id)
    return _tokens(request, c, user, error=None if ok else "That token is not yours or was already revoked.")


# ------------------------------------------------------------------- people
def _people(request: Request, c: AppContext, new_invite: dict[str, Any] | None = None, error: str | None = None):
    return _render(
        request,
        c,
        "partials/people.html",
        people=c.users.list_users(),
        invites=c.users.list_invites(),
        new_invite=new_invite,
        error=error,
    )


@operator.get("/users", response_class=HTMLResponse)
def people_page(request: Request, c: AppContext = Depends(navigation_ctx)):
    return _render(
        request,
        c,
        "users.html",
        active="users",
        people=c.users.list_users(),
        invites=c.users.list_invites(),
        new_invite=None,
        error=None,
    )


@operator.post("/users/invites", response_class=HTMLResponse)
def make_invite(request: Request, name: str = Form(""), c: AppContext = Depends(navigation_ctx)):
    try:
        inv, raw = c.users.create_invite(name)
    except ApiError as e:
        return _people(request, c, error=e.message)
    return _people(request, c, new_invite={"name": inv["name"], "url": c.users.invite_url(raw)})


@operator.post("/users/invites/{invite_id}/revoke", response_class=HTMLResponse)
def revoke_invite(invite_id: int, request: Request, c: AppContext = Depends(navigation_ctx)):
    ok = c.users.revoke_invite(invite_id)
    return _people(request, c, error=None if ok else "That invite was already used or revoked.")


@operator.post("/users/{user_id}/remove", response_class=HTMLResponse)
def remove_user(user_id: int, request: Request, c: AppContext = Depends(navigation_ctx)):
    ok = c.users.remove_user(user_id)
    return _people(request, c, error=None if ok else "That person was already removed.")
