"""Durable browser setup status around the same wallet setup used by the CLI.

The connection's process lock covers validation, registration and the full rescan. A new process can detect
an abandoned job by acquiring that lock; resume uses the registered config and secret, never saved form data.
"""

from __future__ import annotations

import datetime as dt
import json
import re
import threading
from contextlib import ExitStack
from types import SimpleNamespace
from urllib.parse import urlsplit

from pydantic import BaseModel, Field, model_validator
from tally_connectors.base import ConnectorError
from tally_connectors.bitcoin.client import DEFAULT_RPC_URL, RpcError, parse_auth
from tally_connectors.bitcoin.descriptors import (
    DescriptorError,
    build_descriptors,
    descriptor_pair,
    has_root_key,
    has_root_key_in_descriptors,
    route_descriptor_inputs,
)

from ..errors import ApiError
from . import bitcoin_setup, retirement


class BitcoinSetupIn(BaseModel):
    id: str = Field(default="bitcoin", pattern=r"^[A-Za-z0-9_-]+$", max_length=64)
    name: str = Field(default="Bitcoin wallet", max_length=100)
    xpub: list[str] = Field(default_factory=list, max_length=20)
    descriptor: list[str] = Field(default_factory=list, max_length=2)
    wallet: str | None = Field(default=None, max_length=200)
    threshold: int | None = Field(default=None, ge=1, le=20)
    script: str | None = Field(default=None, pattern=r"^(pkh|sh-wpkh|wpkh|tr|sh|wsh|sh-wsh)$")
    birthday: dt.date | None = None
    min_confirmations: int = Field(default=1, ge=0)
    rpc_url: str = Field(default=DEFAULT_RPC_URL, max_length=2048)
    rpc_auth: str = Field(default="", max_length=4096, repr=False)
    cookie_file: str | None = Field(default=None, max_length=4096)
    confirm_root_xpub: bool = False

    @model_validator(mode="before")
    @classmethod
    def route_pasted_descriptors(cls, values):
        if isinstance(values, dict):
            keys, descriptors = route_descriptor_inputs(values.get("xpub") or [], values.get("descriptor") or [])
            return {**values, "xpub": keys, "descriptor": descriptors}
        return values

    @model_validator(mode="after")
    def validate_setup(self):
        if self.id == "manual":
            raise ValueError("manual is reserved for statement imports")
        if sum(bool(x) for x in (self.xpub, self.descriptor, self.wallet)) != 1:
            raise ValueError("choose public keys, two descriptors, or an existing wallet")
        if self.cookie_file:
            raise ValueError("cookie files can only be configured with the server CLI; enter RPC credentials here")
        if not self.rpc_auth:
            raise ValueError("enter RPC username:password")
        if self.rpc_auth.startswith("@"):
            raise ValueError("credential files can only be configured with the server CLI; enter RPC credentials here")
        url = urlsplit(self.rpc_url)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username
            or url.password
            or url.query
            or url.fragment
        ):
            raise ValueError("RPC URL must be http or https, with credentials in the separate field")
        try:
            parse_auth(self.rpc_auth)
            if self.xpub:
                build_descriptors(self.xpub, threshold=self.threshold, script=self.script)
            if self.descriptor:
                descriptor_pair(self.descriptor)
            if (has_root_key(self.xpub) or has_root_key_in_descriptors(self.descriptor)) and not self.confirm_root_xpub:
                raise DescriptorError(
                    "This is a root-level public key, even if its origin label shows an account path. "
                    "Tally derives receive/change addresses directly from it. This is usually wrong for "
                    "account-based wallets, but Electrum standard-seed wallets can use a root key. "
                    "Compare the first receive address with the source wallet. If it differs, export "
                    "account-level xpubs or use public descriptors; otherwise confirm the address check."
                )
        except (ConnectorError, DescriptorError) as e:
            raise ValueError(
                str(e)
                .replace(
                    "--threshold only applies to multisig (sh / wsh / sh-wsh)",
                    "Required signatures only applies to multisig",
                )
                .replace("--threshold N", "Required signatures")
                .replace("--threshold", "Required signatures")
                .replace("pass --script", "choose an Address type")
                .replace("--script", "Address type")
            ) from e
        return self

    def arguments(self):
        values = self.model_dump()
        values["connector_id"] = values.pop("id")
        values["birthday"] = self.birthday.isoformat() if self.birthday else None
        return SimpleNamespace(**values)


def _now():
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def get_job(sync, job_id: int, *, detect_interrupted=False) -> dict:
    job = sync.db.one("SELECT * FROM bitcoin_setup_jobs WHERE id=?", (job_id,))
    if not job:
        raise ApiError("not_found", "no such Bitcoin setup", 404)
    if detect_interrupted and job["status"] in ("queued", "running"):
        try:
            with sync.connection_lock(job["connector_id"]):
                sync.db.execute(
                    "UPDATE bitcoin_setup_jobs SET status='interrupted', finished_at=? "
                    "WHERE id=? AND status IN ('queued','running')",
                    (_now(), job_id),
                )
        except ApiError as e:
            if e.status != 409:
                raise
        job = sync.db.one("SELECT * FROM bitcoin_setup_jobs WHERE id=?", (job_id,))
    conn = sync.db.one("SELECT kind, config_json FROM connectors WHERE id=?", (job["connector_id"],))
    job["can_resume"] = bool(
        conn
        and conn["kind"] == "bitcoin"
        and json.loads(conn["config_json"]).get("wallet")
        and job["status"] in ("failed", "interrupted")
    )
    job["first_receive_address"] = json.loads(conn["config_json"]).get("first_receive_address") if conn else None
    latest = sync.db.one("SELECT MAX(id) AS id FROM bitcoin_setup_jobs WHERE connector_id=?", (job["connector_id"],))
    job["can_edit"] = not conn and job["status"] in ("failed", "interrupted") and latest["id"] == job_id
    # Offer recovery beside the failure, even after setup registered the feed. This is
    # a presentation hint, not deletion authorization; SyncService.remove owns locks
    # and preserves imported history, including that of previously linked feeds.
    job["can_remove_connection"] = bool(
        conn
        and conn["kind"] == "bitcoin"
        and job["status"] in ("failed", "interrupted")
        and latest["id"] == job_id
        and not sync.db.one(
            "SELECT 1 FROM account_links WHERE connector_id=? AND status='mapped'", (job["connector_id"],)
        )
    )
    # Saved public setup details are only read by the operator's edit form, never status responses.
    job.pop("form_json", None)
    return job


def list_jobs(sync) -> list[dict]:
    return [
        get_job(sync, r["id"])
        for r in sync.db.query("SELECT MAX(id) AS id FROM bitcoin_setup_jobs GROUP BY connector_id ORDER BY id DESC")
    ]


def available_id(sync) -> str:
    used = {
        r["id"]
        for r in sync.db.query(
            "SELECT id FROM connectors UNION SELECT connector_id AS id FROM feed_retirements UNION SELECT connector_id AS id FROM bitcoin_setup_jobs WHERE status!='done'"
        )
    }
    candidate, suffix = "bitcoin", 2
    while candidate in used:
        candidate, suffix = f"bitcoin-{suffix}", suffix + 1
    return candidate


def edit_form(sync, job_id: int) -> dict:
    job = get_job(sync, job_id, detect_interrupted=True)
    if not job["can_edit"]:
        raise ApiError("conflict", "This setup cannot be edited. Resume the saved connection from Feeds.", 409)
    row = sync.db.one("SELECT form_json FROM bitcoin_setup_jobs WHERE id=?", (job_id,))
    form = json.loads(row["form_json"] or "{}")
    form.update(id=job["connector_id"], name=job["name"])
    for field in ("xpub", "descriptor"):
        form[field] = "\n".join(form.get(field, []))
    return {k: v for k, v in form.items() if v is not None}


def remove_failed(sync, job_id: int) -> None:
    job = get_job(sync, job_id)
    cid = job["connector_id"]
    with sync.connection_lock(cid):
        job = get_job(sync, job_id)
        if job["connector_id"] != cid or not job["can_edit"]:
            raise ApiError(
                "conflict", "This setup cannot be removed here. Use the connection's Remove action on Feeds.", 409
            )
        sync.db.execute("DELETE FROM bitcoin_setup_jobs WHERE connector_id=?", (job["connector_id"],))


def _message(e, secret):
    message = (
        str(e)
        if isinstance(e, (ConnectorError, DescriptorError, ValueError))
        else "Could not complete setup; check the node connection and try again."
    )
    if isinstance(e, RpcError):
        message = f"Bitcoin Core rejected setup (RPC code {e.code}); check the node and wallet configuration."
    if secret:
        for part in (secret, secret.partition(":")[2]):
            if part:
                message = message.replace(part, "[redacted]")
    return message[:1000]


def preview_address(sync, values: dict) -> dict:
    """Ask the node for address #0 so the root-key confirmation has something to compare. Saves nothing."""
    args = BitcoinSetupIn.model_validate({**values, "confirm_root_xpub": True}).arguments()
    try:
        with sync.connection_lock(args.connector_id):
            rpc, config, _, _ = bitcoin_setup.prepare(args)
            rpc.http.close()
    except Exception as e:
        return {"address": None, "problem": _message(e, args.rpc_auth)}
    return {"address": config.get("first_receive_address"), "problem": None}


def start(
    sync, body: BitcoinSetupIn | None = None, *, resume_id: int | None = None, edit_id: int | None = None
) -> dict:
    if resume_id is not None:
        previous = get_job(sync, resume_id, detect_interrupted=True)
        if not previous["can_resume"]:
            raise ApiError("conflict", "this setup cannot be resumed; start a new connection", 409)
        cid = previous["connector_id"]
    else:
        assert body is not None
        cid = body.id
    previous = get_job(sync, edit_id) if edit_id is not None else None
    lock = ExitStack()
    reserved = False
    try:
        for connection_id in sorted({cid, previous["connector_id"]} if previous else {cid}):
            lock.enter_context(sync.connection_lock(connection_id))
        retirement.check_reconnect(sync, cid, "bitcoin")
        if edit_id is not None:
            latest = get_job(sync, edit_id)
            if latest["connector_id"] != previous["connector_id"] or not latest["can_edit"]:
                raise ApiError("conflict", "This setup has changed. Return to Feeds to see its current status.", 409)
        conn = sync.db.one("SELECT * FROM connectors WHERE id=?", (cid,))
        if resume_id is None:
            if conn:
                raise ApiError(
                    "conflict", "a feed with this id already exists; resume its setup or choose another id", 409
                )
            args = body.arguments()
            other = (
                None
                if previous and cid == previous["connector_id"]
                else sync.db.one(
                    "SELECT id FROM bitcoin_setup_jobs WHERE connector_id=? AND status!='done' LIMIT 1", (cid,)
                )
            )
            if other:
                raise ApiError(
                    "conflict",
                    "This connection ID already has a setup. Edit it on Feeds or choose a different ID.",
                    409,
                )
            try:
                rpc, _, _, _ = bitcoin_setup.prepare(args)
                rpc.http.close()
            except Exception as e:
                raise ApiError("validation", _message(e, args.rpc_auth), 422) from e
            from .service import PENDING_CONFIG

            cur = sync.db.execute(
                "INSERT OR IGNORE INTO connectors(id,kind,display_name,enabled,config_json,created_at) "
                "VALUES(?,'bitcoin',?,0,?,?)",
                (cid, args.name or cid, PENDING_CONFIG, _now()),
            )
            if not cur.rowcount:
                raise ApiError("conflict", "a feed with this id is being connected; choose another id", 409)
            reserved = True
        else:
            if not conn or conn["kind"] != "bitcoin":
                raise ApiError("conflict", "the Bitcoin feed has been removed; connect it again", 409)
            cfg = sync.config(cid)
            args = SimpleNamespace(
                connector_id=cid,
                name=conn["display_name"],
                xpub=[],
                descriptor=cfg.get("descriptors") or [],
                wallet=None if cfg.get("descriptors") else cfg["wallet"],
                threshold=None,
                script=None,
                birthday=cfg.get("birthday"),
                min_confirmations=cfg.get("min_confirmations", 1),
                rpc_url=cfg["rpc_url"],
                rpc_auth=sync._read_secret(cid) or "",
                cookie_file=cfg.get("cookie_file"),
            )
        # Any earlier process using this id is gone: we hold the same lock it would have held.
        sync.db.execute(
            "UPDATE bitcoin_setup_jobs SET status='interrupted', finished_at=? "
            "WHERE connector_id=? AND status IN ('queued','running')",
            (_now(), cid),
        )
        if edit_id is not None:
            job_id = edit_id
            with sync.db.transaction() as db:
                db.execute(
                    # Completed history on the target ID must not hide this older repaired job on Feeds.
                    "DELETE FROM bitcoin_setup_jobs WHERE connector_id IN (?,?) AND id!=?",
                    (previous["connector_id"], cid, job_id),
                )
                db.execute(
                    "UPDATE bitcoin_setup_jobs SET connector_id=?, name=?, status='queued', progress=NULL, import_seconds=NULL, error=NULL, started_at=?, finished_at=NULL, form_json=? WHERE id=?",
                    (cid, args.name or cid, _now(), body.model_dump_json(exclude={"rpc_auth", "cookie_file"}), job_id),
                )
        else:
            cur = sync.db.execute(
                "INSERT INTO bitcoin_setup_jobs(connector_id,name,status,started_at,form_json) VALUES(?,?,'queued',?,?)",
                (
                    cid,
                    args.name or cid,
                    _now(),
                    body.model_dump_json(exclude={"rpc_auth", "cookie_file"}) if body else None,
                ),
            )
            job_id = int(cur.lastrowid)
        threading.Thread(
            target=_execute, args=(sync, job_id, args, lock), daemon=True, name=f"bitcoin-{job_id}"
        ).start()
    except BaseException:
        sync._release(cid, reserved)
        lock.__exit__(None, None, None)
        raise
    return get_job(sync, job_id)


def _execute(sync, job_id, args, lock):
    def report(message):
        # CLI output also contains descriptors and filesystem paths. Only the numeric progress is public.
        if match := re.fullmatch(r"\s*rescanning … (\d+)%", message):
            sync.db.execute("UPDATE bitcoin_setup_jobs SET progress=? WHERE id=?", (int(match[1]) / 100, job_id))
        elif match := re.fullmatch(r"\s*waiting on Bitcoin Core … (\d+)s", message):
            sync.db.execute("UPDATE bitcoin_setup_jobs SET import_seconds=? WHERE id=?", (int(match[1]), job_id))

    done = False
    try:
        sync.db.execute("UPDATE bitcoin_setup_jobs SET status='running' WHERE id=?", (job_id,))
        bitcoin_setup._add(sync, sync.ctx.settings, args, report)
        sync.db.execute(
            "UPDATE bitcoin_setup_jobs SET status='done', progress=1, finished_at=? WHERE id=?", (_now(), job_id)
        )
        done = True
    except Exception as e:
        sync.db.execute(
            "UPDATE bitcoin_setup_jobs SET status='failed', error=?, finished_at=? WHERE id=?",
            (_message(e, args.rpc_auth), _now(), job_id),
        )
    finally:
        sync._release(args.connector_id, True)  # only removes a pre-validation placeholder, never a registered wallet
        lock.__exit__(None, None, None)
    if done:
        try:
            sync.run(args.connector_id, wait=False)
        except ApiError:
            pass  # The feed card still offers Refresh if discovery could not start.
