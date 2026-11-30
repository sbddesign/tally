"""Connector / sync endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import BaseModel
from tally_connectors import setups

from ..auth import Authed, Operator
from ..context import AppContext, ctx, instance_ctx
from ..errors import ApiError
from ..sync import bitcoin_jobs, retirement
from ..sync.service import INBOX_MAX_BYTES, setup_hint

book_router = APIRouter(tags=["uploads"], dependencies=[Authed])

router = APIRouter(prefix="/v1", tags=["sync"], dependencies=[Authed])
# Connecting, re-keying and removing feeds stores or discards credentials that reach bank data: the shared key only.
operator = APIRouter(prefix="/v1", tags=["sync"], dependencies=[Operator])


def _svc(c: AppContext):
    if c.sync is None:
        raise ApiError("conflict", "sync layer unavailable", 409)
    return c.sync


async def read_upload(file: UploadFile) -> bytes:
    """Read an upload without buffering more than the inbox limit (+1 byte, so the service can reject it)."""
    chunks: list[bytes] = []
    size = 0
    while size <= INBOX_MAX_BYTES:
        chunk = await file.read(1024 * 256)
        if not chunk:
            break
        chunks.append(chunk)
        size += len(chunk)
    return b"".join(chunks)


@router.get("/connectors")
def connectors(c: AppContext = Depends(instance_ctx)):
    return {"connectors": _svc(c).list_connectors()}


def kind_descriptions() -> list[dict]:
    """Every connector kind: what a browser can connect (with the fields to fill) and what needs the server."""
    out = []
    for kind, setup in setups():
        entry: dict = {"kind": kind, "browser": setup is not None}
        if kind == "bitcoin":
            out.append({"kind": kind, "browser": True, "title": "Bitcoin wallet", "setup_url": "/v1/bitcoin/setups"})
            continue
        if setup is not None:
            entry.update(
                title=setup.title,
                blurb=setup.blurb,
                fields=[
                    {"name": f.name, "label": f.label, "secret": f.secret, "placeholder": f.placeholder, "help": f.help}
                    for f in setup.fields
                ],
            )
        else:
            entry["setup_hint"] = setup_hint({"kind": kind, "id": kind}).replace("`", "")
        out.append(entry)
    return out


@router.get("/connectors/kinds")
def connector_kinds():
    return {"kinds": kind_descriptions()}


@operator.post("/bitcoin/setups", status_code=202)
def start_bitcoin_setup(body: bitcoin_jobs.BitcoinSetupIn, c: AppContext = Depends(instance_ctx)):
    return bitcoin_jobs.start(_svc(c), body)


@operator.get("/bitcoin/setups/{job_id}")
def bitcoin_setup_status(job_id: int, c: AppContext = Depends(instance_ctx)):
    return bitcoin_jobs.get_job(_svc(c), job_id)


@operator.post("/bitcoin/setups/{job_id}/resume", status_code=202)
def resume_bitcoin_setup(job_id: int, c: AppContext = Depends(instance_ctx)):
    return bitcoin_jobs.start(_svc(c), resume_id=job_id)


class ConnectIn(BaseModel):
    kind: str
    values: dict[str, str]
    id: str | None = None
    name: str | None = None
    replace: bool = False


class CredentialIn(BaseModel):
    values: dict[str, str]


@operator.post("/connectors", status_code=201)
def connect(body: ConnectIn, c: AppContext = Depends(instance_ctx)):
    conn, run = _svc(c).connect(
        body.kind, body.values, display_name=body.name, connector_id=body.id, replace=body.replace
    )
    return {"connector": conn, "run": run}


@operator.put("/connectors/{connector_id}/credential")
def update_credential(connector_id: str, body: CredentialIn, c: AppContext = Depends(instance_ctx)):
    conn, run = _svc(c).update_credential(connector_id, body.values)
    return {"connector": conn, "run": run}


@operator.get("/disconnected-feeds")
def disconnected_feeds(c: AppContext = Depends(instance_ctx)):
    return {"feeds": retirement.list_retired(_svc(c))}


@operator.get("/connectors/{connector_id}/disconnect")
def disconnect_preview(connector_id: str, c: AppContext = Depends(instance_ctx)):
    svc = _svc(c)
    with svc.connection_lock(connector_id):
        return retirement.preview(svc, connector_id)


@operator.delete("/connectors/{connector_id}")
def remove_connector(connector_id: str, c: AppContext = Depends(instance_ctx), impact_token: str | None = None):
    _svc(c).remove(connector_id, expected_token=impact_token)
    return {"ok": True}


@router.get("/connectors/{connector_id}/accounts")
def connector_accounts(connector_id: str, c: AppContext = Depends(instance_ctx)):
    svc = _svc(c)
    if connector_id not in {r["id"] for r in svc.list_connectors()}:
        raise ApiError("not_found", f"no connector {connector_id!r}", 404)
    return {"accounts": svc.links(connector_id)}


class LinkIn(BaseModel):
    book_id: str | None = None
    ledger_account: str | None = None
    status: str | None = None
    assert_balance: bool | None = None
    history_start: str | None = None
    valuation_account: str | None = None  # "" clears it; omit to leave unchanged


@router.put("/connectors/{connector_id}/accounts/{external_id}/link")
def set_link(connector_id: str, external_id: str, body: LinkIn, c: AppContext = Depends(instance_ctx)):
    return _svc(c).set_link(
        connector_id,
        external_id,
        ledger_account=body.ledger_account,
        book_id=body.book_id,
        status=body.status,
        assert_balance=body.assert_balance,
        history_start=body.history_start,
        valuation_account=body.valuation_account,
    )


@router.get("/connectors/{connector_id}/files")
@book_router.get("/connectors/{connector_id}/files")
def connector_files(connector_id: str, c: AppContext = Depends(ctx)):
    """The file inbox of a filedrop connector: {account folder: [{name, size, modified}]}."""
    return {"files": _svc(c).list_files(connector_id)}


@router.post("/connectors/{connector_id}/accounts/{external_id}/files", status_code=201)
@book_router.post("/connectors/{connector_id}/accounts/{external_id}/files", status_code=201)
async def upload_file(connector_id: str, external_id: str, file: UploadFile = File(...), c: AppContext = Depends(ctx)):
    """Drop a transactions CSV, a `.rules` file, `balances.csv` or `account.json` into an account folder."""
    data = await read_upload(file)
    path = _svc(c).store_file(connector_id, external_id, file.filename or "", data)
    return {"account": external_id, "name": path.name, "size": len(data)}


@router.post("/connectors/{connector_id}/sync", status_code=202)
def start_sync(
    connector_id: str,
    dry_run: bool = False,
    wait: bool = False,
    from_date: str | None = Query(default=None, alias="from"),
    c: AppContext = Depends(instance_ctx),
):
    run = _svc(c).run(connector_id, dry_run=dry_run, from_date=from_date, wait=wait)
    return {"run_id": run["id"], "status": run["status"], "run": run}


@router.get("/sync/runs")
def runs(
    limit: int = Query(default=50, ge=1, le=500), connector_id: str | None = None, c: AppContext = Depends(instance_ctx)
):
    return {"runs": _svc(c).list_runs(limit, connector_id)}


@router.get("/sync/runs/{run_id}")
def run(run_id: int, c: AppContext = Depends(instance_ctx)):
    r = _svc(c).get_run(run_id)
    if not r:
        raise ApiError("not_found", f"no run {run_id}", 404)
    return r


@book_router.get("/statement-imports")
def statement_import_history(account: str, c: AppContext = Depends(ctx)):
    svc = _svc(c)
    link = svc.manual_link(account)
    if link is None:
        raise ApiError("not_found", "No manual account with this path in this book.", 404)
    return {"imports": svc.import_history(link["external_id"])}


@book_router.post("/statement-imports/{import_id}/retry")
def retry_statement_import(import_id: int, c: AppContext = Depends(ctx)):
    return {"run": _svc(c).retry_import(import_id)}
