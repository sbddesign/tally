"""Who am I, and (for the operator) who else is here: users and invites as JSON, so it is all scriptable."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ..auth import Authed, Operator, Principal, require_auth
from ..context import AppContext, instance_ctx
from ..errors import ApiError
from ..users import INVITE_DAYS

me_router = APIRouter(prefix="/v1", tags=["users"], dependencies=[Authed])
router = APIRouter(prefix="/v1/users", tags=["users"], dependencies=[Operator])


def _public_user(row: dict) -> dict:
    return {k: v for k, v in row.items() if k != "handle"}


def _public_invite(row: dict) -> dict:
    return {k: v for k, v in row.items() if k not in ("handle", "token_hash")}


@me_router.get("/me")
def me(p: Principal = Depends(require_auth)):
    return p.to_dict()


@router.get("")
def list_users(c: AppContext = Depends(instance_ctx)):
    return {"users": [_public_user(u) for u in c.users.list_users()]}


class InviteBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    days: int = Field(default=INVITE_DAYS, ge=1, le=365)


@router.get("/invites")
def list_invites(c: AppContext = Depends(instance_ctx)):
    return {"invites": [_public_invite(i) for i in c.users.list_invites()]}


@router.post("/invites", status_code=201)
def create_invite(body: InviteBody, c: AppContext = Depends(instance_ctx)):
    invite, raw = c.users.create_invite(body.name, days=body.days)
    out = {"invite": _public_invite(invite), "token": raw, "url": c.users.invite_url(raw)}
    if not c.settings.passkeys_enabled:
        out["warning"] = c.settings.passkey_warning or (
            "TALLY_PUBLIC_URL is not set: the URL is relative and passkeys will not work until it is"
        )
    return out


@router.delete("/invites/{invite_id}")
def revoke_invite(invite_id: int, c: AppContext = Depends(instance_ctx)):
    if not c.users.revoke_invite(invite_id):
        raise ApiError("not_found", f"no pending invite {invite_id}", 404)
    return {"ok": True}


@router.delete("/{user_id}")
def remove_user(user_id: int, c: AppContext = Depends(instance_ctx)):
    if not c.users.remove_user(user_id):
        raise ApiError("not_found", f"no user {user_id}", 404)
    return {"ok": True}
