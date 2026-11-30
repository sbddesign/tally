"""Settings → Agent connections. Setup never shares the operator's key."""

import json
import shlex

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import RedirectResponse

from ..agents import AgentService
from ..auth import Principal, require_browser
from ..context import AppContext, navigation_ctx
from ..errors import ApiError
from .routes import _render

router = APIRouter(include_in_schema=False)


def render(request, c, actor, *, new=None, token=None, error=None):
    url = c.settings.public_url or str(request.base_url).rstrip("/")
    book_id = c.book_id
    if new and new["book_scope"] is not None and book_id not in new["book_scope"]:
        book_id = new["book_scope"][0]
    config = (
        {
            "mcpServers": {
                "tally": {
                    "command": "tally-agent",
                    "args": ["mcp"],
                    "env": {"TALLY_URL": url, "TALLY_API_TOKEN": token, "TALLY_BOOK": book_id},
                }
            }
        }
        if token
        else None
    )
    response = _render(
        request,
        c,
        "agents.html",
        active="settings",
        agents=AgentService(c.db).list(actor),
        books=c.books.list(),
        new_agent=new,
        agent_token=token,
        agent_book_id=book_id,
        mcp_config=json.dumps(config, indent=2) if config else None,
        install_command=(
            "( tally_installer=$(mktemp) && trap 'rm -f \"$tally_installer\"' EXIT && "
            f'curl -fsSL {shlex.quote(url + "/install.sh?mcp=1")} -o "$tally_installer" && '
            f'TALLY_URL={shlex.quote(url)} TALLY_MCP_ONLY=1 sh "$tally_installer" )'
        ),
        error=error,
    )
    response.headers["Cache-Control"] = "no-store"
    # no-referrer makes Chromium send Origin:null on form POSTs, which CSRF checks rightly reject.
    response.headers["Referrer-Policy"] = "same-origin"
    return response


@router.get("/settings/agents")
def connections(request: Request, c: AppContext = Depends(navigation_ctx), actor: Principal = Depends(require_browser)):
    return render(request, c, actor)


@router.post("/settings/agents")
def create(
    request: Request,
    name: str = Form(""),
    scope: str = Form("all"),
    book_ids: list[str] = Form(default_factory=list),
    c: AppContext = Depends(navigation_ctx),
    actor: Principal = Depends(require_browser),
):
    try:
        known_ids = {book["id"] for book in c.books.list()}
        if scope not in ("all", "selected"):
            raise ApiError("validation", "choose all books or selected books", 422)
        if scope == "selected" and any(book_id not in known_ids for book_id in book_ids):
            raise ApiError("validation", "a selected book no longer exists; choose the books again", 422)
        selected = None if scope == "all" else book_ids
        new, raw = AgentService(c.db).create(actor, name, selected)
    except ApiError as e:
        return render(request, c, actor, error=e.message)
    # One-time reveal deliberately stays on POST: plaintext credentials never enter a URL or a
    # server-side flash store. Confirming a browser re-POST creates another independent connection;
    # the person can revoke it from this list. A future PRG flow needs a bounded secret handoff.
    return render(request, c, actor, new=new, token=raw)


@router.post("/settings/agents/{agent_id}/revoke")
def revoke(
    agent_id: int,
    request: Request,
    c: AppContext = Depends(navigation_ctx),
    actor: Principal = Depends(require_browser),
):
    try:
        AgentService(c.db).revoke(actor, agent_id)
    except ApiError as e:
        return render(request, c, actor, error=e.message)
    base = f"/b/{c.book_id}" if request.path_params.get("book_id") else ""
    return RedirectResponse(f"{base}/settings/agents", status_code=303)
