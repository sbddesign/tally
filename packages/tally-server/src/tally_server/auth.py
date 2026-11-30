"""Who is asking: the shared API key (the *operator*) or an invited person.

Credentials, checked in this order (the first one presented decides; a wrong bearer never falls back to a cookie):
- `Authorization: Bearer <token>` — the shared key, or a personal token minted on the Settings page;
- the `tally_session` cookie set after a passkey login;
- the `tally_token` cookie set by pasting the shared key into /login.

Cookie-authenticated writes must come from our own pages. SameSite=Lax alone is not enough here: `ts.net` is a
public suffix, so every machine on the tailnet is *same-site* with tally and a form on one of them could post with
the operator's cookie. `_same_origin` checks the provenance browsers attach to every such request (Sec-Fetch-Site,
Origin, Referer); a cookie on a write from elsewhere counts as no credential at all. Bearer requests are unaffected.
"""

from __future__ import annotations

import hmac
import json
import logging
import re
from dataclasses import asdict, dataclass
from typing import Literal
from urllib.parse import urlsplit

from fastapi import Depends, HTTPException, Request, Response

from .settings import Settings
from .users import SESSION_DAYS

log = logging.getLogger("tally.auth")

COOKIE = "tally_token"  # the shared key, verbatim (legacy web login; still supported)
SESSION_COOKIE = "tally_session"  # a random session id issued after a passkey login
COOKIE_MAX_AGE = 365 * 24 * 3600
OPERATOR = "operator"
SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})
_UNSET = object()


@dataclass(frozen=True)
class Principal:
    kind: Literal["operator", "user", "agent"]
    name: str
    via: Literal["bearer-shared", "bearer-personal", "cookie-shared", "session", "bearer-agent"]
    user_id: int | None = None
    agent_id: int | None = None
    book_scope: tuple[str, ...] | None = None

    @property
    def is_operator(self) -> bool:
        return self.kind == "operator"

    def to_dict(self) -> dict:
        result = asdict(self)
        if self.agent_id is None:
            result.pop("agent_id")
        if self.kind != "agent" or self.book_scope is None:
            result.pop("book_scope")
        return result

    def can_access_book(self, book_id: str) -> bool:
        return self.book_scope is None or book_id in self.book_scope


def _bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def shared_key_ok(settings: Settings, token: str | None) -> bool:
    return bool(settings.token) and token is not None and hmac.compare_digest(token, settings.token)


def request_host(request: Request) -> str:
    """The host the browser addressed (first X-Forwarded-Host behind a proxy, else Host), lowercased."""
    raw = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    return raw.split(",")[0].strip().lower()


def _same_origin(request: Request, settings: Settings) -> bool:
    """Did this write come from one of our own pages? Browsers send Sec-Fetch-Site on every request and Origin on
    every cross-origin POST (form or fetch), so a cross-site or same-site-but-other-host request always shows.
    A request with none of these headers is not a browser (curl, the test client) and is let through."""
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site and fetch_site not in ("same-origin", "none"):
        return False
    allowed = {request_host(request), settings.public_host} - {""}
    origin = request.headers.get("origin")
    if origin:
        return origin != "null" and urlsplit(origin).netloc.lower() in allowed
    referer = request.headers.get("referer")
    if referer:
        return urlsplit(referer).netloc.lower() in allowed
    return True


def _resolve(request: Request) -> Principal | None:
    c = request.app.state.ctx
    bearer = _bearer(request)
    if bearer is not None:
        if shared_key_ok(c.settings, bearer):
            return Principal("operator", OPERATOR, "bearer-shared")
        from .agents import AgentService

        agent = AgentService(c.db).resolve(bearer)
        if agent:
            # Fail closed for every other route, including UI/passkeys and future APIs.
            path = request.url.path
            allowed = request.method == "GET" and path in ("/v1/books", "/v1/me")
            tools_path = re.fullmatch(r"/v1(?:/books/[^/]+)?/(tools(?:/[^/]+)?|today)", path)
            if tools_path:
                suffix = tools_path[1]
                allowed = (request.method == "GET" and suffix in ("tools", "today")) or (
                    request.method == "POST" and suffix.startswith("tools/")
                )
            if not allowed:
                raise HTTPException(403, "agent credentials only grant access to accounting tools")
            scope = None if not agent.get("book_scope_json") else tuple(json.loads(agent["book_scope_json"]))
            m = re.fullmatch(r"/v1/books/([^/]+)(?:/.*)?", path)
            if scope is not None and tools_path and not m:
                raise HTTPException(403, "scoped agent credentials must use explicit book URLs")
            if m and scope is not None and m[1] not in scope:
                raise HTTPException(403, "agent credential is not allowed to access this book")
            return Principal("agent", agent["name"], "bearer-agent", agent_id=agent["id"], book_scope=scope)
        u = c.users.api_token_principal(bearer)
        return Principal("user", u["name"], "bearer-personal", u["id"]) if u else None
    if request.method not in SAFE_METHODS and not _same_origin(request, c.settings):
        log.warning(
            "refused cookie credentials on %s %s from origin %r",
            request.method,
            request.url.path,
            request.headers.get("origin") or request.headers.get("referer"),
        )
        return None
    session = request.cookies.get(SESSION_COOKIE)
    if session:
        u = c.users.session_principal(session)
        if u:
            return Principal("user", u["name"], "session", u["id"])
    if shared_key_ok(c.settings, request.cookies.get(COOKIE)):
        return Principal("operator", OPERATOR, "cookie-shared")
    return None


def resolve(request: Request) -> Principal | None:
    """The request's principal, resolved once per request (a single indexed lookup at most)."""
    cached = getattr(request.state, "principal", _UNSET)
    if cached is _UNSET:
        cached = request.state.principal = _resolve(request)
    return cached


def token_ok(request: Request) -> bool:
    return resolve(request) is not None


def require_auth(request: Request) -> Principal:
    p = resolve(request)
    if p is None:
        raise HTTPException(status_code=401, detail="missing or invalid bearer token")
    return p


def require_operator(request: Request) -> Principal:
    p = require_auth(request)
    if not p.is_operator:
        raise HTTPException(status_code=403, detail="this needs the shared API key, not a personal login")
    return p


Authed = Depends(require_auth)
Operator = Depends(require_operator)


def require_browser(request: Request) -> Principal:
    """Human control plane: a bearer token cannot grant access or approve a repair."""
    p = require_auth(request)
    if p.via not in ("cookie-shared", "session"):
        raise HTTPException(403, "sign in in the browser to manage agent access and approve repairs")
    return p


# ------------------------------------------------------------------ cookies
def set_shared_cookie(resp: Response, token: str, settings: Settings) -> None:
    resp.set_cookie(
        COOKIE, token, max_age=COOKIE_MAX_AGE, httponly=True, samesite="lax", secure=settings.public_https, path="/"
    )


def set_session_cookie(resp: Response, raw: str, settings: Settings) -> None:
    resp.set_cookie(
        SESSION_COOKIE,
        raw,
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=settings.public_https,
        path="/",
    )


def clear_auth_cookies(resp: Response) -> None:
    resp.delete_cookie(SESSION_COOKIE, path="/")
    resp.delete_cookie(COOKIE, path="/")
