"""Connecting feeds from the browser: pick a kind, paste its credential, and the feed is registered and refreshed.

Operator-only (`UiOperator`): a credential reaches bank data, so only the shared server key can add, replace or
remove one; everyone can still refresh, link and upload. The forms are plain pages that redirect on success and
re-render with the error at 200 on failure, like "Add account"; a pasted secret is never echoed back. Kinds that
Bitcoin setup runs in a background worker, with its own form and progress endpoints.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse
from pydantic import ValidationError
from tally_connectors import setups
from tally_core.models import LedgerError

from ..context import AppContext, ctx
from ..errors import ApiError
from ..sync import bitcoin_jobs, retirement
from ..sync.service import FILEDROP_KIND, kind_setup, setup_hint
from .routes import UiOperator, _error, _is_hx, _render

operator = APIRouter(include_in_schema=False, dependencies=[UiOperator])


def _base(request: Request, c: AppContext) -> str:
    return f"/b/{c.book_id}" if request.path_params.get("book_id") else ""


def _kinds(c: AppContext) -> list[dict[str, Any]]:
    """The picker: every kind a person could add, with the existing feed under its default id if there is one."""
    existing = {row["id"]: row for row in c.sync.list_connectors()} if c.sync is not None else {}
    out = []
    for kind, setup in setups():
        if kind == FILEDROP_KIND:
            continue  # accounts you keep yourself are added on Balances
        out.append(
            {
                "kind": kind,
                "setup": setup,
                "connected": existing.get(kind),
                "hint": None if setup else setup_hint({"kind": kind, "id": kind}).replace("`", ""),
            }
        )
    return out


def _setup(kind: str):
    try:
        setup = kind_setup(kind)
    except KeyError:
        setup = None
    if setup is None:
        raise ApiError("not_found", f"{kind} feeds are not connected from the browser", 404)
    return setup


def _form(
    request: Request, c: AppContext, kind: str, *, conn: dict | None, form: dict, error: str | None, reconnect=False
):
    setup = _setup(kind)
    return _render(
        request,
        c,
        "connector_form.html",
        active="feeds",
        kind=kind,
        setup=setup,
        conn=conn,
        form=form,
        error=error,
        reconnect=reconnect,
    )


async def _values(request: Request, kind: str) -> tuple[dict[str, str], dict[str, str]]:
    """The pasted credential fields, kept apart from the rest of the form so they are never re-rendered."""
    data = {k: str(v) for k, v in (await request.form()).items()}
    values = {f.name: data.get(f.name, "") for f in _setup(kind).fields}
    rest = {"id": data.get("id", "").strip(), "name": data.get("name", "").strip()}
    return values, rest


@operator.get("/connectors/new", response_class=HTMLResponse)
def connector_new(request: Request, c: AppContext = Depends(ctx)):
    if c.sync is None:
        return _error(request, c, "The sync layer is not available on this server.")
    return _render(request, c, "connector_new.html", active="feeds", kinds=_kinds(c))


@operator.get("/connectors/new/{kind}", response_class=HTMLResponse)
def connector_form(kind: str, request: Request, c: AppContext = Depends(ctx)):
    if kind == "bitcoin":
        if c.sync is None:
            return _error(request, c, "The sync layer is not available on this server.")
        return _bitcoin_form(request, c, {"id": bitcoin_jobs.available_id(c.sync)}, None)
    try:
        setup = _setup(kind)
    except ApiError as e:
        return _error(request, c, e.message, status=404)
    return _form(request, c, kind, conn=None, form={"id": kind, "name": setup.title}, error=None)


def _bitcoin_form(request, c, form, error, edit_id=None, reconnect=False, address_check=None):
    return _render(
        request,
        c,
        "bitcoin_form.html",
        active="feeds",
        form=form,
        error=error,
        edit_id=edit_id,
        reconnect=reconnect,
        address_check=address_check,
    )


@operator.post("/bitcoin/setups", response_class=HTMLResponse)
async def bitcoin_create(request: Request, c: AppContext = Depends(ctx)):
    return await _bitcoin_submit(request, c)


@operator.post("/bitcoin/setups/{edit_id}/edit", response_class=HTMLResponse)
async def bitcoin_update(edit_id: int, request: Request, c: AppContext = Depends(ctx)):
    return await _bitcoin_submit(request, c, edit_id=edit_id)


def _reconnect_context(c, connector_id, kind):
    row = c.db.one("SELECT * FROM feed_retirements WHERE connector_id=?", (connector_id,))
    if not row or row["status"] != "disconnected" or row["kind"] != kind:
        raise ApiError("conflict", "This disconnected feed changed. Return to Feeds before reconnecting.", 409)
    return row


async def _bitcoin_submit(request: Request, c: AppContext, *, edit_id: int | None = None):
    data = {k: str(v).strip() for k, v in (await request.form()).items()}
    reconnect_id = data.get("reconnect_id")
    if reconnect_id:
        try:
            _reconnect_context(c, reconnect_id, "bitcoin")
        except ApiError as e:
            return _error(request, c, e.message, status=e.status)
        data["id"] = reconnect_id
    try:
        values = {k: v for k, v in data.items() if v}
        for field in ("xpub", "descriptor"):
            values[field] = [line.strip() for line in data.get(field, "").splitlines() if line.strip()]
        if c.sync is None:
            raise ApiError("conflict", "The sync layer is not available on this server.", 409)
        body = bitcoin_jobs.BitcoinSetupIn.model_validate(values)
        job = await run_in_threadpool(bitcoin_jobs.start, c.sync, body, edit_id=edit_id)
    except (ValidationError, ApiError) as e:
        message = e.errors()[0]["msg"].removeprefix("Value error, ") if isinstance(e, ValidationError) else e.message
        # Preserve only keys/descriptors that passed local public-only validation. Never echo a private key.
        safe = {k: v for k, v in data.items() if k not in ("rpc_auth", "xpub", "descriptor")}
        try:
            url = urlsplit(safe.get("rpc_url", ""))
            if url.username or url.password:
                safe.pop("rpc_url", None)
        except ValueError:
            safe.pop("rpc_url", None)
        from tally_connectors.bitcoin.descriptors import DescriptorError, check_descriptor, normalize_key

        for field, check in (("xpub", normalize_key), ("descriptor", check_descriptor)):
            try:
                for line in values.get(field, []):
                    (check_descriptor if "(" in line else check)(line)
                safe[field] = data.get(field, "")
            except DescriptorError:
                pass
        address_check = None
        if isinstance(e, ValidationError) and "root-level public key" in message:
            address_check = await run_in_threadpool(bitcoin_jobs.preview_address, c.sync, values)
        return _bitcoin_form(
            request, c, safe, message, edit_id=edit_id, reconnect=bool(reconnect_id), address_check=address_check
        )
    return RedirectResponse(f"{_base(request, c)}/connectors#bitcoin-setup-{job['id']}", status_code=303)


@operator.get("/bitcoin/setups/{job_id}/edit", response_class=HTMLResponse)
def bitcoin_edit(job_id: int, request: Request, c: AppContext = Depends(ctx)):
    try:
        if c.sync is None:
            raise ApiError("conflict", "The sync layer is not available on this server.", 409)
        form = bitcoin_jobs.edit_form(c.sync, job_id)
    except ApiError as e:
        return _error(request, c, e.message, status=e.status)
    return _bitcoin_form(request, c, form, None, edit_id=job_id)


@operator.post("/bitcoin/setups/{job_id}/remove", response_class=HTMLResponse)
def bitcoin_remove(job_id: int, request: Request, c: AppContext = Depends(ctx)):
    try:
        if c.sync is None:
            raise ApiError("conflict", "The sync layer is not available on this server.", 409)
        bitcoin_jobs.remove_failed(c.sync, job_id)
    except ApiError as e:
        return _error(request, c, e.message, status=e.status)
    return RedirectResponse(f"{_base(request, c)}/connectors", status_code=303)


@operator.get("/bitcoin/setups/{job_id}", response_class=HTMLResponse)
def bitcoin_status(job_id: int, request: Request, c: AppContext = Depends(ctx)):
    if c.sync is None:
        return _error(request, c, "The sync layer is not available on this server.", status=409)
    job = bitcoin_jobs.get_job(c.sync, job_id)
    response = _render(request, c, "partials/bitcoin_setup.html", job=job)
    if _is_hx(request) and job["status"] == "done":
        response.headers["HX-Refresh"] = "true"
    return response


@operator.post("/bitcoin/setups/{job_id}/resume", response_class=HTMLResponse)
def bitcoin_resume(job_id: int, request: Request, c: AppContext = Depends(ctx)):
    try:
        if c.sync is None:
            raise ApiError("conflict", "The sync layer is not available on this server.", 409)
        job = bitcoin_jobs.start(c.sync, resume_id=job_id)
    except ApiError as e:
        return _error(request, c, e.message)
    return RedirectResponse(f"{_base(request, c)}/connectors#bitcoin-setup-{job['id']}", status_code=303)


@operator.post("/connectors", response_class=HTMLResponse)
async def connector_create(request: Request, c: AppContext = Depends(ctx)):
    data = await request.form()
    kind = str(data.get("kind", ""))
    reconnect_id = str(data.get("reconnect_id", ""))
    if reconnect_id:
        try:
            _reconnect_context(c, reconnect_id, kind)
        except ApiError as e:
            return _error(request, c, e.message, status=e.status)
    try:
        values, rest = await _values(request, kind)
        if c.sync is None:
            raise ApiError("conflict", "The sync layer is not available on this server.", 409)
        # The exchange talks to the institution (up to the client's 60 s timeout): off the event loop.
        conn, _ = await run_in_threadpool(
            c.sync.connect,
            kind,
            values,
            display_name=rest["name"] or None,
            connector_id=reconnect_id or rest["id"] or None,
        )
    except ApiError as e:
        if e.status == 404:
            return _error(request, c, e.message, status=404)
        return _form(
            request,
            c,
            kind,
            conn=None,
            form={"id": reconnect_id or data.get("id", kind), "name": data.get("name", "")},
            error=e.message,
            reconnect=bool(reconnect_id),
        )
    return RedirectResponse(f"{_base(request, c)}/connectors#connector-{conn['id']}", status_code=303)


def _existing(c: AppContext, connector_id: str) -> dict:
    conn = next((row for row in c.sync.list_connectors() if row["id"] == connector_id), None) if c.sync else None
    if conn is None:
        raise ApiError("not_found", f"There is no feed called {connector_id!r}.", 404)
    if not conn["connectable"]:
        raise ApiError("conflict", f"{conn['name']} is set up on the server: {conn['setup_hint']}.", 409)
    return conn


@operator.get("/connectors/{connector_id}/credential", response_class=HTMLResponse)
def credential_form(connector_id: str, request: Request, c: AppContext = Depends(ctx)):
    try:
        conn = _existing(c, connector_id)
    except ApiError as e:
        return _error(request, c, e.message, status=e.status if e.status == 404 else 200)
    return _form(request, c, conn["kind"], conn=conn, form={"id": conn["id"], "name": conn["name"]}, error=None)


@operator.post("/connectors/{connector_id}/credential", response_class=HTMLResponse)
async def credential_update(connector_id: str, request: Request, c: AppContext = Depends(ctx)):
    try:
        conn = _existing(c, connector_id)
        values, _ = await _values(request, conn["kind"])
        await run_in_threadpool(c.sync.update_credential, connector_id, values)
    except ApiError as e:
        if e.status == 404:
            return _error(request, c, e.message, status=404)
        conn = next((row for row in c.sync.list_connectors() if row["id"] == connector_id), None)
        if conn is None or not conn["connectable"]:
            return _error(request, c, e.message)
        return _form(
            request, c, conn["kind"], conn=conn, form={"id": conn["id"], "name": conn["name"]}, error=e.message
        )
    return RedirectResponse(f"{_base(request, c)}/connectors#connector-{connector_id}", status_code=303)


@operator.get("/connectors/{connector_id}/disconnect", response_class=HTMLResponse)
def disconnect_form(connector_id: str, request: Request, c: AppContext = Depends(ctx)):
    if c.sync is None:
        return _error(request, c, "The sync layer is not available on this server.")
    try:
        with c.sync.connection_lock(connector_id):
            impact = retirement.preview(c.sync, connector_id)
    except ApiError as e:
        return _error(request, c, e.message, status=e.status)
    return _render(request, c, "connector_disconnect.html", active="feeds", impact=impact)


@operator.get("/connectors/{connector_id}/reconnect", response_class=HTMLResponse)
def reconnect_form(connector_id: str, request: Request, c: AppContext = Depends(ctx)):
    if c.sync is None:
        return _error(request, c, "The sync layer is not available on this server.")
    row = c.db.one("SELECT * FROM feed_retirements WHERE connector_id=?", (connector_id,))
    if not row or row["status"] != "disconnected":
        return _error(request, c, "Finish disconnecting this feed before reconnecting it.", status=409)
    form = {"id": connector_id, "name": row["name"]}
    if row["kind"] == "bitcoin":
        return _bitcoin_form(request, c, form, None, reconnect=True)
    try:
        _setup(row["kind"])
    except ApiError:
        return _error(request, c, setup_hint({"kind": row["kind"], "id": connector_id}))
    return _form(request, c, row["kind"], conn=None, form=form, error=None, reconnect=True)


@operator.post("/connectors/{connector_id}/remove", response_class=HTMLResponse)
async def connector_remove(connector_id: str, request: Request, c: AppContext = Depends(ctx)):
    if c.sync is None:
        return _error(request, c, "The sync layer is not available on this server.")
    data = await request.form()
    try:
        # Older failed-setup buttons can still use the short path when there are no affected accounts.
        # Require the reviewed token for any account history, checking under the mutation's lock.
        with c.sync.connection_lock(connector_id):
            impact = retirement.preview(c.sync, connector_id)
            token = data.get("impact_token")
            if (impact["accounts"] and not token) or (token and token != impact["token"]):
                return _render(
                    request,
                    c,
                    "connector_disconnect.html",
                    active="feeds",
                    impact=impact,
                    error="Review the current affected accounts before disconnecting.",
                )
        await run_in_threadpool(c.sync.remove, connector_id, expected_token=impact["token"])
    except ApiError as e:
        return _error(request, c, e.message)
    except (OSError, LedgerError):
        return _error(
            request, c, "Cleanup is incomplete and refreshes are stopped. Return to Feeds to retry disconnecting."
        )
    if _is_hx(request):
        return HTMLResponse("", headers={"HX-Redirect": f"{_base(request, c)}/connectors"})
    return RedirectResponse(f"{_base(request, c)}/connectors", status_code=303)
