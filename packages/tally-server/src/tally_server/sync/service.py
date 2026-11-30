"""Runs connector syncs and keeps the operational state in SQLite."""

from __future__ import annotations

import copy
import datetime as dt
import fcntl
import hashlib
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
import uuid
from collections.abc import Callable
from contextlib import ExitStack, contextmanager
from decimal import Decimal
from functools import wraps
from pathlib import Path
from typing import Any

import httpx
from tally_connectors import DateWindow, Snapshot, get_connector_class, needs_reauth
from tally_connectors.base import BalancePoint, ConnectorError, ExternalAccount, ExternalTxn
from tally_connectors.filedrop import csvrules
from tally_connectors.filedrop.connector import FiledropConnector
from tally_core.models import LedgerError
from tally_core.writer import Replace

from ..accounts import add_accounts
from ..context import AppContext
from ..errors import ApiError
from . import imports as statement_imports
from . import journal_delta as jd
from . import retirement, transfers
from . import warnings as feed_warnings
from .freshness import chain_lag, node_lag_text
from .freshness import state as freshness_state
from .vocabulary import words as feed_words

log = logging.getLogger("tally.sync")

DEFAULT_HISTORY_DAYS = 90
OVERLAP_DAYS = 7
FILEDROP_KIND = "filedrop"
INBOX_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")  # account folders and file names; no dot-files
INBOX_SUFFIXES = (".csv", ".rules", ".json")
INBOX_MAX_BYTES = 10 * 1024 * 1024
CONNECTOR_ID = re.compile(r"^[A-Za-z0-9_-]+$")

# The built-in feed behind "manual accounts": one filedrop connector every server has, whose account folders are
# created from the web UI rather than discovered. Its uploads are previewed in a dot-directory the connector never
# reads, so a half-mapped file cannot break a scheduled run.
MANUAL_ID = "manual"
MANUAL_NAME = "Manual imports"
PENDING_CONFIG = json.dumps({"pending": True})  # a connector row reserved by `connect` until its secret is stored
STALE_RUN = dt.timedelta(hours=6)  # a run row still "running" after this long belongs to a process that died


class PendingUploads(ApiError):
    """A link would import statement rows nobody reviewed. `preview` is what to show and confirm."""

    def __init__(self, message: str, preview: dict):
        super().__init__("pending_uploads", message, 409)
        self.preview = preview


def _pending(row: dict) -> bool:
    return not row.get("enabled", 1) and (row.get("config_json") or "") == PENDING_CONFIG


STAGING_DIR = ".staging"
ACCOUNT_ROOTS = ("assets", "liabilities")
CURRENCY = re.compile(r"^[A-Z]{2,10}$")


def slugify(name: str) -> str:
    """An inbox folder name for a display name: 'Workplace 401(k)' -> 'workplace-401k'."""
    bare = re.sub(r"[^a-z0-9\s_-]+", "", name.lower())
    return re.sub(r"[\s_-]+", "-", bare).strip("-")


def ledger_sign(ledger_account: str) -> int:
    """People state a debt as the amount owed; the ledger holds liabilities as negative balances."""
    return -1 if ledger_account.split(":", 1)[0] == "liabilities" else 1


MONEY_LIMIT = Decimal("1e15")


def _money_value(value: Decimal, what: str) -> Decimal:
    """A money amount a person typed: finite and within what hledger's decimals can hold, checked before any
    side effect so a bad value never leaves a half-created account behind."""
    if not value.is_finite() or abs(value) >= MONEY_LIMIT:
        raise ApiError("validation", f"the {what} must be a plain number below {MONEY_LIMIT:,.0f}", 422)
    return value


def kind_setup(kind: str):
    """The browser setup a kind declares (`ConnectorSetup`), or None when it is set up on the server."""
    return getattr(get_connector_class(kind), "setup", None)


def setup_hint(conn: dict) -> str:
    """How to (re)create a connector's secret, per kind: on the Feeds page when the kind can be connected from the
    browser, otherwise the server command."""
    kind, cid = conn["kind"], conn["id"]
    try:
        browser = kind_setup(kind) is not None
    except KeyError:
        browser = False
    if browser:
        return "add its credential on the Feeds page (Update credential on its card)"
    if kind == "bitcoin":
        return f"run `tally-server bitcoin add {cid} --xpub … --rpc-auth …` on the server"
    return f"run `tally-server connectors add {cid} --kind {kind} --secret …` on the server"


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def needs_secret(kind: str) -> bool:
    return bool(getattr(get_connector_class(kind), "needs_secret", True))


def reauth_target(kind: str | None) -> dict | None:
    """Where a person re-authenticates a lapsed login for this kind of connector, if the kind has such a place."""
    if not kind:
        return None
    try:
        cls = get_connector_class(kind)
    except KeyError:
        return None
    url = getattr(cls, "reauth_url", None)
    if not url:
        return None
    return {"service": getattr(cls, "reauth_service", None) or kind, "url": url}


# Runs are read with their connector's kind so a run dict can say where to fix an auth-required failure.
RUN_SELECT = "SELECT r.*, c.kind AS connector_kind FROM sync_runs r LEFT JOIN connectors c ON c.id = r.connector_id"


def assignment_guard(fn):
    @wraps(fn)
    def guarded(self, connector_id, *args, **kwargs):
        with self._guard:
            if connector_id in self._active:
                raise ApiError("conflict", "Cannot change assignments during a running refresh", 409)
            with self.connection_lock(connector_id):
                retirement.ensure_active(self, connector_id)
                return fn(self, connector_id, *args, **kwargs)

    return guarded


def _balance_difference(row: dict, currency: str, when: dt.date, source: Decimal, book: Decimal) -> str:
    return (
        f"{row['ledger_account']} ({row['connector_id']}/{row['external_id']}): "
        f"feed reported {jd.money(source, currency)} at {when.isoformat()}, "
        f"book has {jd.money(book, currency)} "
        f"(difference {jd.money(source - book, currency)})"
    )


class SyncService:
    def __init__(self, ctx: AppContext):
        self.ctx = ctx
        self.db = ctx.db
        self.factories: dict[str, Callable[[], object]] = {}  # tests inject connectors here
        self._guard = threading.RLock()
        self._root = self
        self._active: dict[str, int] = {}
        self._run_locks = {}
        self.allowed_book_ids: set[str] | None = None
        from . import bitcoin_jobs

        for row in self.db.query("SELECT id FROM bitcoin_setup_jobs WHERE status IN ('queued','running')"):
            bitcoin_jobs.get_job(self, row["id"], detect_interrupted=True)
        statement_imports.recover_interrupted(self)

    @contextmanager
    def connection_lock(self, connector_id):
        directory = self.ctx.settings.registry_dir / ".sync-locks"
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / hashlib.sha256(connector_id.encode()).hexdigest()
        with path.open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as e:
                raise ApiError(
                    "conflict",
                    "A refresh or assignment change for this connection is running; retry when it finishes",
                    409,
                ) from e
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def for_book(self, context: AppContext):
        """Bind journal operations to a book while sharing the root worker, locks, budget and staging."""
        service = copy.copy(self)
        service.ctx = context
        return service

    def _ensure_feed_scope(self, connector_id: str) -> None:
        if self.allowed_book_ids is None:
            return
        # Reconnected feeds can restore a removed link's destination during _stage.
        # Include retained ownership before fetching, while assignments are locked.
        for link in self.db.query(
            "SELECT book_id FROM account_links WHERE connector_id=? "
            "UNION SELECT book_id FROM account_destinations WHERE connector_id=?",
            (connector_id, connector_id),
        ):
            if link["book_id"] and link["book_id"] not in self.allowed_book_ids:
                raise ApiError(
                    "forbidden", "this shared feed also updates books outside this agent connection's scope", 403
                )

    @contextmanager
    def manual_files_lock(self, *, wait: bool = False):
        """Serialize accepted file changes with snapshot reads; deletion keeps its nonblocking guard."""
        directory = self.ctx.settings.registry_dir / ".sync-locks"
        directory.mkdir(parents=True, exist_ok=True)
        with (directory / "manual-files").open("a") as lock:
            deadline = time.monotonic() + (2 if wait else 0)
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError as e:
                    if time.monotonic() >= deadline:
                        raise ApiError(
                            "conflict", "A manual account file change or deletion is running; retry shortly", 409
                        ) from e
                    time.sleep(0.01)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    # ---------------------------------------------------------- connectors
    def register(
        self, kind: str, *, display_name: str, connector_id: str, secret: str | None, config: dict | None = None
    ) -> None:
        with self.connection_lock(connector_id):
            self._register_locked(
                kind, display_name=display_name, connector_id=connector_id, secret=secret, config=config
            )

    def _register_locked(
        self, kind: str, *, display_name: str, connector_id: str, secret: str | None, config: dict | None = None
    ) -> None:
        retirement.check_reconnect(self, connector_id, kind)
        get_connector_class(kind)  # validate
        if connector_id == MANUAL_ID and kind != FILEDROP_KIND:
            raise ApiError("conflict", f"{MANUAL_ID!r} is reserved for the built-in manual-accounts feed", 409)
        config = dict(config or {})
        if kind == FILEDROP_KIND:
            config.setdefault("dir", str((self.ctx.settings.inbox_dir / connector_id).resolve()))
            config.setdefault("institution", display_name)
        if secret is not None:
            self._write_secret(connector_id, secret)
        with self.db.transaction() as db:
            db.execute(
                "INSERT INTO connectors(id, kind, display_name, enabled, config_json, created_at) VALUES(?,?,?,1,?,?) "
                "ON CONFLICT(id) DO UPDATE SET kind=excluded.kind, display_name=excluded.display_name, "
                "config_json=excluded.config_json, enabled=1",
                (connector_id, kind, display_name, json.dumps(config or {}), _now()),
            )

            db.execute("DELETE FROM feed_retirements WHERE connector_id=?", (connector_id,))

    def _secret_path(self, connector_id: str) -> Path:
        return self.ctx.settings.secrets_dir / connector_id

    def _write_secret(self, connector_id: str, secret: str) -> None:
        p = self._secret_path(connector_id)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(secret.strip() + "\n")

    def _read_secret(self, connector_id: str) -> str | None:
        p = self._secret_path(connector_id)
        return p.read_text(encoding="utf-8").strip() if p.exists() else None

    def connect(
        self,
        kind: str,
        values: dict,
        *,
        display_name: str | None = None,
        connector_id: str | None = None,
        replace: bool = False,
        discover: bool = True,
        http: Any = None,
    ) -> tuple[dict, dict | None]:
        """Connect a feed from what a person pasted: validate, turn the values into the stored secret through the
        kind's `prepare_setup`, register, and start a discovery run. Everything that can be checked cheaply is
        checked before `prepare_setup`, because a SimpleFIN setup token is consumed by it. Returns the connector
        and the discovery run (None when one could not start right now)."""
        try:
            setup = kind_setup(kind)
        except KeyError as e:
            raise ApiError("validation", f"unknown connector kind {kind!r}", 422) from e
        if setup is None:
            raise ApiError("validation", f"{kind} feeds are set up on the server, not from the browser", 422)
        cid = (connector_id or kind).strip()
        if not CONNECTOR_ID.match(cid):
            raise ApiError("validation", "the feed id may only contain letters, digits, - and _", 422)
        if cid == MANUAL_ID:
            raise ApiError("conflict", f"{MANUAL_ID!r} is reserved for the built-in manual-accounts feed", 409)
        with self.connection_lock(cid):
            retirement.check_reconnect(self, cid, kind)
            clean = {f.name: str(values.get(f.name) or "").strip() for f in setup.fields}
            missing = [f.label for f in setup.fields if not clean[f.name]]
            if missing:
                raise ApiError("validation", f"{', '.join(missing)} is required", 422)
            row = self.db.one("SELECT kind, display_name, enabled, config_json FROM connectors WHERE id=?", (cid,))
            if row and _pending(row):
                raise ApiError("conflict", f"{cid!r} is being connected right now; try again in a moment", 409)
            if row and not replace:
                raise ApiError("conflict", f"a feed called {cid!r} already exists; update its credential instead", 409)
            if row and row["kind"] != kind:
                raise ApiError("conflict", f"{cid!r} is a {row['kind']} feed, not {kind}", 409)
            name = (display_name or "").strip() or (row["display_name"] if row else setup.title)
            reserved = False
            if not row:
                # Reserve the id in the database before the exchange, so two requests (or processes) connecting the
                # same id cannot both spend a single-use token and then silently overwrite each other's secret.
                # The placeholder is disabled and hidden until the credential is stored; a crash leaves one behind,
                # which the next startup sweeps.
                cur = self.db.execute(
                    "INSERT OR IGNORE INTO connectors(id, kind, display_name, enabled, config_json, created_at) "
                    "VALUES(?,?,?,0,?,?)",
                    (cid, kind, name, PENDING_CONFIG, _now()),
                )
                if cur.rowcount == 0:
                    raise ApiError("conflict", f"{cid!r} is being connected right now; try again in a moment", 409)
                reserved = True
            try:
                secret, config = get_connector_class(kind).prepare_setup(clean, http=http)
            except ConnectorError as e:
                self._release(cid, reserved)
                raise ApiError("validation", str(e), 422) from e
            except httpx.HTTPError as e:  # unreachable, DNS, timeout: a plain sentence, not a traceback
                self._release(cid, reserved)
                raise ApiError("validation", f"could not reach {setup.title}: {e}", 422) from e
            except BaseException:
                self._release(cid, reserved)
                raise
            previous = self.config(cid) if row else {}
            retired = self.db.one("SELECT impact_json FROM feed_retirements WHERE connector_id=?", (cid,))
            if retired and not row:
                previous = {"mode": json.loads(retired["impact_json"] or "{}").get("mode")}
            if previous.get("mode") and config.get("mode") and previous["mode"] != config["mode"]:
                self._release(cid, reserved)
                # A test-mode key must never feed real books, nor the reverse (Stripe rk_test_ / rk_live_).
                raise ApiError(
                    "validation",
                    f"this feed was connected with a {previous['mode']}-mode key; a {config['mode']}-mode key "
                    "cannot replace it. Connect it as a new feed instead.",
                    422,
                )
            merged = {**previous, **config}
            self._register_locked(kind, display_name=name, connector_id=cid, secret=secret, config=merged)
            if row:
                self.db.execute("UPDATE account_state SET max_balance_date=NULL WHERE connector_id=?", (cid,))
            conn = next(c for c in self.list_connectors() if c["id"] == cid)
        run = None
        if discover:
            try:
                run = self.run(cid, wait=False)
            except ApiError as e:
                if e.status not in (409, 429):  # already running / budget spent: the card says so
                    raise
        return conn, run

    def _release(self, connector_id: str, reserved: bool) -> None:
        if reserved:
            self.db.execute(
                "DELETE FROM connectors WHERE id=? AND enabled=0 AND config_json=?", (connector_id, PENDING_CONFIG)
            )

    def update_credential(self, connector_id: str, values: dict, *, http: Any = None) -> tuple[dict, dict | None]:
        """Replace an existing feed's secret with a freshly pasted one; links and history stay."""
        row = self.db.one("SELECT kind FROM connectors WHERE id=?", (connector_id,))
        if not row:
            raise ApiError("not_found", f"no connector {connector_id!r}", 404)
        return self.connect(row["kind"], values, connector_id=connector_id, replace=True, http=http)

    def remove(self, connector_id: str, *, expected_token: str | None = None) -> None:
        """Forget a feed: its links, staged data and secret go; the books keep every entry it imported, its run
        history stays readable, and the import index stays so connecting the same id again never re-imports.
        Its balance assertions are cleared through the writer (the file stays included, empty), never deleted."""
        if not self.db.one("SELECT 1 FROM connectors WHERE id=?", (connector_id,)):
            raise ApiError("not_found", f"no connector {connector_id!r}", 404)
        if connector_id == MANUAL_ID:
            raise ApiError("conflict", "the built-in manual-accounts feed cannot be removed", 409)
        with self.connection_lock(connector_id):
            books = self.ctx.books.list() if self.ctx.books else [{"id": self.ctx.book_id}]
            for book in books:
                self._recover_book(self.ctx.for_book(book["id"]), connector_id)
            impact = retirement.preview(self, connector_id)
            if expected_token is not None and impact["token"] != expected_token:
                raise ApiError(
                    "conflict", "This feed changed. Review the affected accounts again before disconnecting.", 409
                )
            self._remove_locked(connector_id, impact)

    def _remove_locked(self, connector_id: str, impact: dict) -> None:
        with self._guard:
            # `_active` covers this process; the run table covers a sync the daemon is doing while the operator
            # removes the feed from the CLI in another process. A run older than STALE_RUN is a crashed process,
            # not a live sync, and must not block removal forever.
            live = self.db.one(
                "SELECT id FROM sync_runs WHERE connector_id=? AND status IN ('queued','running') AND started_at > ? "
                "ORDER BY id DESC LIMIT 1",
                (connector_id, (dt.datetime.now(dt.UTC) - STALE_RUN).isoformat(timespec="seconds")),
            )
            if connector_id in self._active or live:
                which = f" (run {live['id']})" if live else ""
                raise ApiError(
                    "conflict", f"a sync for {connector_id!r} is running{which}; try again when it is done", 409
                )
            self._active[connector_id] = 0  # parks the id so no run starts meanwhile; falsy, so nothing polls it
        try:
            with self.db.transaction() as db:
                db.execute(
                    "INSERT INTO feed_retirements(connector_id,kind,name,status,impact_json,started_at) "
                    "VALUES(?,?,?,'disconnecting',?,?) ON CONFLICT(connector_id) DO UPDATE SET status='disconnecting'",
                    (
                        connector_id,
                        impact["kind"],
                        impact["name"],
                        json.dumps({k: v for k, v in impact.items() if k != "token"}),
                        _now(),
                    ),
                )
                db.execute("UPDATE connectors SET enabled=0 WHERE id=?", (connector_id,))
            books = self.ctx.books.list() if self.ctx.books else [{"id": self.ctx.book_id}]
            contexts = [self.ctx.for_book(book["id"]) for book in books]
            for context in contexts:
                # Recover a journal write whose index update was interrupted before dropping its mapping.
                self._recover_book(context, connector_id)
            for context in contexts:
                f = jd.assertions_file(connector_id)
                if (context.ledger.journal_dir / f).exists():
                    context.writer.commit(
                        [Replace(f, jd.render_assertions(connector_id, [], None))],
                        message=f"sync({connector_id}): removed",
                    )
            # Delete the credential before dropping retry metadata. A failed unlink remains recoverable.
            self._secret_path(connector_id).unlink(missing_ok=True)
            with self.db.transaction() as db:
                db.execute(
                    "INSERT OR REPLACE INTO account_destinations(connector_id, external_id, book_id, ledger_account) "
                    "SELECT connector_id, external_id, written_book_id, written_account FROM account_links "
                    "WHERE connector_id=? AND written_book_id IS NOT NULL",
                    (connector_id,),
                )
                for table in (
                    "account_links",
                    "staged_txns",
                    "staged_accounts",
                    "account_state",
                    "feed_warning_reviews",
                ):
                    db.execute(f"DELETE FROM {table} WHERE connector_id=?", (connector_id,))
                db.execute("DELETE FROM connectors WHERE id=?", (connector_id,))
                db.execute("DELETE FROM bitcoin_setup_jobs WHERE connector_id=?", (connector_id,))
                db.execute(
                    "UPDATE feed_retirements SET status='disconnected', disconnected_at=? WHERE connector_id=?",
                    (_now(), connector_id),
                )
            self.factories.pop(connector_id, None)
        except Exception:
            self.db.execute("UPDATE feed_retirements SET status='cleanup_failed' WHERE connector_id=?", (connector_id,))
            raise
        finally:
            with self._guard:
                self._active.pop(connector_id, None)

    def connector(self, connector_id: str):
        retirement.ensure_active(self, connector_id)
        if connector_id in self.factories:
            return self.factories[connector_id]()
        row = self.db.one("SELECT * FROM connectors WHERE id=?", (connector_id,))
        if not row:
            raise ApiError("not_found", f"no connector {connector_id!r}", 404)
        cls = get_connector_class(row["kind"])
        secret = self._read_secret(connector_id)
        if secret is None and needs_secret(row["kind"]):
            raise ApiError("conflict", f"connector {connector_id!r} has no stored secret; {setup_hint(row)}", 409)
        return cls(connector_id, secret, json.loads(row["config_json"] or "{}"))

    def _connector_class(self, connector_id: str) -> type | None:
        row = self.db.one("SELECT kind FROM connectors WHERE id=?", (connector_id,))
        try:
            return get_connector_class(row["kind"]) if row else None
        except KeyError:
            return None

    def _required_accounts(self, connector_id: str) -> list[str]:
        cls = self._connector_class(connector_id)
        hook = getattr(cls, "required_accounts", None)
        return list(hook(self.config(connector_id), connector_id)) if hook else []

    def config(self, connector_id: str) -> dict:
        row = self.db.one("SELECT config_json FROM connectors WHERE id=?", (connector_id,))
        if not row:
            raise ApiError("not_found", f"no connector {connector_id!r}", 404)
        return json.loads(row["config_json"] or "{}")

    # ---------------------------------------------------------------- inbox
    def inbox_dir(self, connector_id: str) -> Path:
        row = self.db.one("SELECT kind, config_json FROM connectors WHERE id=?", (connector_id,))
        if not row:
            raise ApiError("not_found", f"no connector {connector_id!r}", 404)
        if row["kind"] != FILEDROP_KIND:
            raise ApiError("conflict", f"connector {connector_id!r} is a {row['kind']} feed; it has no file inbox", 409)
        d = json.loads(row["config_json"] or "{}").get("dir")
        if not d:
            raise ApiError("conflict", f"connector {connector_id!r} has no inbox directory configured", 409)
        return Path(d)

    def store_file(self, connector_id: str, account: str, name: str, data: bytes) -> Path:
        """Serialize uploads with account deletion and refuse a deleted manual folder."""
        if connector_id == MANUAL_ID:
            with self._guard, self.manual_files_lock(wait=True):
                self._manual_account(account)
                return self._store_file(connector_id, account, name, data)
        return self._store_file(connector_id, account, name, data)

    def _store_file(self, connector_id: str, account: str, name: str, data: bytes) -> Path:
        """Save an uploaded file as `<inbox>/<account>/<name.lower()>`; the account folder is created on first use."""
        # The connector's conventions are lowercase (`*.csv`, `balances.csv`, `account.json`, `csv.rules`) and
        # Linux is case-sensitive, so the stored name is lowercased rather than accepted and then ignored.
        name = Path(name).name.lower()
        if not INBOX_NAME.match(account) or account in (".", ".."):
            raise ApiError("validation", "account folder: letters, digits, . _ - only", 422)
        if not INBOX_NAME.match(name) or not name.endswith(INBOX_SUFFIXES):
            raise ApiError("validation", f"file name must end in {', '.join(INBOX_SUFFIXES)}", 422)
        if len(data) > INBOX_MAX_BYTES:
            raise ApiError("validation", f"file is larger than {INBOX_MAX_BYTES // (1024 * 1024)} MB", 422)
        owner = self.db.one(
            "SELECT book_id FROM account_links WHERE connector_id=? AND external_id=?", (connector_id, account)
        )
        if owner and owner["book_id"] and owner["book_id"] != self.ctx.book_id:
            raise ApiError("conflict", "This upload belongs to another book; open that book to import files", 409)
        folder = self.inbox_dir(connector_id) / account
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / name
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, target)
        return target

    def list_files(self, connector_id: str) -> dict[str, list[dict]]:
        """{account folder: [{name, size, modified}]} for a filedrop connector's inbox."""
        root = self.inbox_dir(connector_id)
        out: dict[str, list[dict]] = {}
        if not root.is_dir():
            return out
        for folder in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")):
            owner = self.db.one(
                "SELECT book_id FROM account_links WHERE connector_id=? AND external_id=?", (connector_id, folder.name)
            )
            if owner and owner["book_id"] and owner["book_id"] != self.ctx.book_id:
                continue
            files = []
            for f in sorted(p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")):
                st = f.stat()
                files.append(
                    {
                        "name": f.name,
                        "size": st.st_size,
                        "modified": dt.datetime.fromtimestamp(st.st_mtime, dt.UTC).isoformat(timespec="seconds"),
                    }
                )
            out[folder.name] = files
        return out

    # ------------------------------------------------------ manual accounts
    def ensure_builtin(self) -> None:
        """Create the `manual` feed once; never touch an existing row (the operator may have renamed it), but
        refuse to run with one that cannot hold manual accounts."""
        # Existing valid state is read-only and must remain usable while another process refreshes.
        self.db.execute("DELETE FROM connectors WHERE enabled=0 AND config_json=?", (PENDING_CONFIG,))
        row = self.db.one("SELECT kind, config_json FROM connectors WHERE id=?", (MANUAL_ID,))
        if row:
            self._validate_builtin(row)
        else:
            with self.connection_lock(MANUAL_ID):
                self._ensure_builtin_locked()

    def _ensure_builtin_locked(self) -> None:
        row = self.db.one("SELECT kind, config_json FROM connectors WHERE id=?", (MANUAL_ID,))
        if not row:
            self._register_locked(FILEDROP_KIND, display_name=MANUAL_NAME, connector_id=MANUAL_ID, secret=None)
        else:
            self._validate_builtin(row)

    @staticmethod
    def _validate_builtin(row: dict) -> None:
        if row["kind"] != FILEDROP_KIND or not json.loads(row["config_json"] or "{}").get("dir"):
            raise RuntimeError(
                f"connector {MANUAL_ID!r} is reserved for the built-in manual-accounts feed (kind filedrop with an "
                f"inbox directory) but the database holds a {row['kind']} connector under that id; rename or "
                "remove it"
            )

    def manual_link(self, ledger_account: str) -> dict | None:
        """The mapped `manual` link behind a ledger account, or None when a feed (or nothing) owns it."""
        if not self.db.one("SELECT 1 FROM connectors WHERE id=?", (MANUAL_ID,)):
            return None
        return next(
            (
                link
                for link in self.links(MANUAL_ID)
                if link["status"] == "mapped"
                and link["book_id"] == self.ctx.book_id
                and link["ledger_account"] == ledger_account
            ),
            None,
        )

    def add_manual_account(
        self,
        *,
        name: str,
        ledger_account: str,
        currency: str = "USD",
        opening: Decimal | None = None,
        opening_date: dt.date | None = None,
        valuation_account: str | None = None,
        assert_balance: bool = True,
    ) -> dict:
        """Create an account the household keeps by hand: declare it, give it an inbox folder under the `manual`
        feed and a mapped link, and (optionally) record its first statement balance. `opening` is what the person
        sees (a debt is stated as the amount owed). Without a starting balance no sync runs: an empty folder must
        stay invisible until the first file or balance arrives, or the engine would book a zero opening balance."""
        with self._guard, self.connection_lock(MANUAL_ID):
            if opening is not None:
                self._ensure_feed_scope(MANUAL_ID)
            if MANUAL_ID in self._active:
                raise ApiError("conflict", "Wait for the manual feed refresh before adding an account", 409)
            self._ensure_builtin_locked()
            name = " ".join(name.split())
            slug = slugify(name)
            if slug:
                slug += "-" + uuid.uuid4().hex
            if not name or not INBOX_NAME.match(slug):
                raise ApiError("validation", "the name needs at least one letter or digit", 422)
            ledger_account = " ".join(ledger_account.split())
            parts = ledger_account.split(":")
            if len(parts) < 2 or not all(parts) or parts[0] not in ACCOUNT_ROOTS or "  " in ledger_account:
                raise ApiError("validation", "the ledger path must look like assets:name or liabilities:name", 422)
            currency = (currency or "USD").strip().upper()
            if not CURRENCY.match(currency):
                raise ApiError("validation", "currency must be a code such as USD or BTC", 422)
            valuation_account = " ".join((valuation_account or "").split()) or None
            if valuation_account and not assert_balance:
                raise ApiError("validation", "booking market-value changes requires balance checking", 422)
            if valuation_account == ledger_account:
                raise ApiError("validation", "the valuation account must differ from the account itself", 422)
            if opening is not None and not assert_balance:
                raise ApiError(
                    "validation", "a starting balance needs balance checking; turn it on or leave it blank", 422
                )
            if opening is not None and opening_date is None:
                raise ApiError("validation", "a starting balance needs the date it was taken", 422)
            if opening is not None:
                opening = _money_value(opening, "starting balance")
            owner = self.db.one(
                "SELECT connector_id FROM account_links WHERE status='mapped' AND ledger_account=? AND book_id=?",
                (ledger_account, self.ctx.book_id),
            )
            if owner:
                raise ApiError(
                    "conflict", f"{ledger_account} is already linked to the {owner['connector_id']} feed", 409
                )
            if any(
                slugify(link["external"].get("name", "")) == slugify(name) and link["book_id"] == self.ctx.book_id
                for link in self.links(MANUAL_ID)
            ):
                raise ApiError(
                    "conflict", f"an account called {name!r} already exists in this book; choose another name", 409
                )
            if (self.inbox_dir(MANUAL_ID) / slug).exists() or self.db.one(
                "SELECT 1 FROM account_links WHERE connector_id=? AND external_id=?", (MANUAL_ID, slug)
            ):
                raise ApiError("conflict", f"an account called {name!r} already exists; choose another name", 409)

            add_accounts(self.ctx, [ledger_account, *([valuation_account] if valuation_account else [])])
            meta = {"name": name, "institution": MANUAL_NAME, "currency": currency}
            self._store_file(MANUAL_ID, slug, csvrules.ACCOUNT_FILE, (json.dumps(meta, indent=2) + "\n").encode())
            signed = None
            if opening is not None:
                signed = (opening * ledger_sign(ledger_account)).quantize(jd.quantum(currency))
                self._write_balances(slug, [BalancePoint(date=opening_date, balance=signed)], currency)
            now = _now()
            acct = ExternalAccount(
                id=slug,
                institution=MANUAL_NAME,
                name=name,
                currency=currency,
                balance=signed if signed is not None else Decimal("0"),
                balance_date=opening_date or self.ctx.ledger.today,
                balance_history=[BalancePoint(date=opening_date, balance=signed)] if signed is not None else [],
            )
            with self.db.transaction() as db:
                db.execute(
                    "INSERT INTO account_links(connector_id, external_id, status, first_seen, last_seen) VALUES(?,?,'unmapped',?,?)",
                    (MANUAL_ID, slug, now, now),
                )
                db.execute(
                    "INSERT INTO staged_accounts(connector_id, external_id, snapshot_json, fetched_at) VALUES(?,?,?,?)",
                    (MANUAL_ID, slug, json.dumps(acct.summary()), now),
                )
            link = self._set_link(
                MANUAL_ID,
                slug,
                ledger_account=ledger_account,
                book_id=self.ctx.book_id,
                status="mapped",
                assert_balance=assert_balance,
                valuation_account=valuation_account or "",
            )
        link["opening_run"] = None
        if signed is not None:
            # With a statement on file the account is visible to the engine, and the person expects to see the
            # balance they just typed: book the opening balance now rather than at the next refresh. The
            # "at the bank" figure is only ever written by a run, so a page never claims a balance that the
            # books do not hold yet; the caller learns how the run went.
            try:
                link["opening_run"] = self.run(MANUAL_ID, wait=True)["status"]
            except ApiError as e:
                if e.status not in (409, 429):
                    raise
                link["opening_run"] = "queued"
        return link

    def rename_account(self, old: str, new: str) -> dict:
        from ..account_rename import rename_account

        return rename_account(self, old, new)

    def record_balance(self, slug: str, date: dt.date, balance: Decimal) -> dict | None:
        """Add (or correct) a dated statement balance for a manual account and refresh it. `balance` is what the
        person sees; the ledger sign is applied here. Returns the run, or None when a refresh cannot start right
        now (the next one picks the file up)."""
        with self._guard:
            self._ensure_feed_scope(MANUAL_ID)
            link = self._manual_account(slug)
            if not link["assert_balance"]:
                # Preserve the existing assignment lock order before taking the file lock.
                self.set_link(MANUAL_ID, slug, book_id=self.ctx.book_id, assert_balance=True)
            with self.manual_files_lock(wait=True):
                self._record_balance_file(slug, date, balance)
        return self._refresh_manual()

    def _record_balance_file(self, slug: str, date: dt.date, balance: Decimal) -> None:
        link = self._manual_account(slug)
        currency = self._staged_currency(MANUAL_ID, slug)
        signed = (_money_value(balance, "balance") * ledger_sign(link["ledger_account"])).quantize(jd.quantum(currency))
        folder = self.inbox_dir(MANUAL_ID) / slug
        points: list[BalancePoint] = []
        if (folder / csvrules.BALANCES_FILE).exists():
            try:
                points = [p for p, _ in csvrules.read_balances(folder / csvrules.BALANCES_FILE)]
            except ConnectorError as e:
                raise ApiError("conflict", f"the existing {csvrules.BALANCES_FILE} cannot be read: {e}", 409) from e
        points = [p for p in points if p.date != date] + [BalancePoint(date=date, balance=signed)]
        self._write_balances(slug, points, currency)

    def _refresh_manual(self) -> dict | None:
        """Start a refresh of the manual feed; None when one is already running or the daily budget is spent
        (the files are in place either way, so the next refresh imports them)."""
        try:
            return self.run(MANUAL_ID, wait=False)
        except ApiError as e:
            if e.status in (409, 429):
                return None
            raise

    def _write_balances(self, slug: str, points: list[BalancePoint], currency: str) -> None:
        lines = ["date,balance,currency"] + [
            f"{p.date.isoformat()},{p.balance},{currency}" for p in sorted(points, key=lambda p: p.date)
        ]
        self._store_file(MANUAL_ID, slug, csvrules.BALANCES_FILE, ("\n".join(lines) + "\n").encode())

    def _manual_account(self, slug: str) -> dict:
        link = self.db.one(
            "SELECT * FROM account_links WHERE connector_id=? AND external_id=? AND status='mapped'", (MANUAL_ID, slug)
        )
        if not link or not link["ledger_account"] or link["book_id"] != self.ctx.book_id:
            raise ApiError("not_found", f"no manual account {slug!r}", 404)
        return link

    # ------------------------------------------------------- import wizard
    def _staging(self, slug: str) -> Path:
        self._manual_account(slug)
        return self.inbox_dir(MANUAL_ID) / STAGING_DIR / slug

    def stage_upload(self, slug: str, name: str, data: bytes) -> str:
        """Park an uploaded CSV where no sync can see it, named after today so monthly exports never overwrite
        each other. Returns the stored file name."""
        with self._guard, self.manual_files_lock(wait=True):
            return self._stage_upload(slug, name, data)

    def _stage_upload(self, slug: str, name: str, data: bytes) -> str:
        # Exports are called things like "Venmo Export (1).csv": keep the name recognisable, make it safe.
        p = Path(Path(name).name.lower())
        name = re.sub(r"[^a-z0-9._-]+", "-", p.stem).strip("-.") + p.suffix
        if not name.endswith(".csv") or not INBOX_NAME.match(name):
            raise ApiError("validation", "upload a .csv file", 422)
        if len(data) > INBOX_MAX_BYTES:
            raise ApiError("validation", f"file is larger than {INBOX_MAX_BYTES // (1024 * 1024)} MB", 422)
        folder = self._staging(slug)
        folder.mkdir(parents=True, exist_ok=True)
        live = self.inbox_dir(MANUAL_ID) / slug
        base = f"{self.ctx.ledger.today.isoformat()}-{name[:-4]}"
        # Never reuse a name: a second same-day upload must not replace a staged file (whose old rules would
        # then preview the wrong file) or, once committed, an earlier source file already in the books.
        stored = base + ".csv"
        n = 1
        while (
            (folder / stored).exists()
            or (live / stored).exists()
            or self.db.one(
                "SELECT 1 FROM statement_imports WHERE book_id=? AND external_id=? AND file_name=?",
                (self.ctx.book_id, slug, stored),
            )
        ):
            n += 1
            stored = f"{base}-{n}.csv"
        tmp = folder / (stored + ".tmp")
        tmp.write_bytes(data)
        os.replace(tmp, folder / stored)
        return stored

    def staged_file(self, slug: str, name: str) -> Path:
        if not INBOX_NAME.match(name) or not name.endswith(".csv"):
            raise ApiError("not_found", f"no staged file {name!r}", 404)
        p = self._staging(slug) / name
        if not p.is_file():
            raise ApiError("not_found", f"no staged file {name!r}; upload it again", 404)
        return p

    def preview_import(self, slug: str, name: str, rules_text: str) -> list[ExternalTxn]:
        """Write the rules beside the staged file and read it through hledger, exactly as the import will."""
        with self._guard, self.manual_files_lock(wait=True):
            return self._preview_import(slug, name, rules_text)

    def _preview_import(self, slug: str, name: str, rules_text: str) -> list[ExternalTxn]:
        csv_path = self.staged_file(slug, name)
        rules = csv_path.with_name(csv_path.name + ".rules")
        tmp = rules.with_name(rules.name + ".tmp")
        tmp.write_text(rules_text, encoding="utf-8")
        os.replace(tmp, rules)
        try:
            rows = csvrules.run_hledger_print(csv_path, rules)
            txns = csvrules.rows_to_txns(rows, slug, {})
        except ConnectorError as e:
            raise ApiError("validation", str(e), 422) from e
        txns.sort(key=lambda t: (t.posted, t.id))
        return txns

    def commit_import(self, slug: str, name: str) -> dict | None:
        """Move a previewed file (rules first, so the connector never sees the CSV without them) into the account
        folder and refresh. Returns the run, or None when a refresh cannot start now (the next one imports it)."""
        with self._guard, self.manual_files_lock(wait=True):
            self._ensure_feed_scope(MANUAL_ID)
            row = statement_imports.accept(self, slug, name)
        if row["status"] == "source_changed":
            raise ApiError("conflict", row["message"], 409)
        if row["status"] in ("completed", "completed_with_warnings", "completed_empty") and row["run_id"]:
            return self.get_run(row["run_id"])
        return self._refresh_manual()

    def import_history(self, slug: str) -> list[dict]:
        return statement_imports.history(self, slug)

    def retry_import(self, import_id: int) -> dict | None:
        self._ensure_feed_scope(MANUAL_ID)
        row = self.db.one("SELECT * FROM statement_imports WHERE id=? AND book_id=?", (import_id, self.ctx.book_id))
        if row is None:
            raise ApiError("not_found", "No such import in this book.", 404)
        return self.commit_import(row["external_id"], row["file_name"])

    def list_connectors(self) -> list[dict]:
        out = []
        for row in self.db.query("SELECT * FROM connectors ORDER BY (id = ?), id", (MANUAL_ID,)):
            if _pending(row) or self.db.one("SELECT 1 FROM feed_retirements WHERE connector_id=?", (row["id"],)):
                continue  # reserved by a connect still exchanging its credential
            last = self.db.one(
                f"{RUN_SELECT} WHERE r.connector_id=? AND r.dry_run=0 ORDER BY r.id DESC LIMIT 1", (row["id"],)
            )
            counts = (
                self.db.one(
                    "SELECT SUM(status='mapped') AS mapped, SUM(status='unmapped') AS unmapped, SUM(status='ignored') AS ignored "
                    "FROM account_links WHERE connector_id=?",
                    (row["id"],),
                )
                or {}
            )
            try:
                setup = kind_setup(row["kind"])
            except KeyError:
                setup = None
            out.append(
                {
                    "id": row["id"],
                    "kind": row["kind"],
                    "kind_title": setup.title if setup else row["kind"],
                    "connectable": setup is not None,  # its credential can be (re)entered in the browser
                    "name": row["display_name"],
                    "builtin": row["id"] == MANUAL_ID,
                    "enabled": bool(row["enabled"]),
                    "has_secret": (
                        self._read_secret(row["id"]) is not None
                        or row["id"] in self.factories
                        or not needs_secret(row["kind"])
                    ),
                    "accounts": {k: int(counts.get(k) or 0) for k in ("mapped", "unmapped", "ignored")},
                    "last_run": self.get_run(last["id"]) if last else None,
                    "active_run": self._active.get(row["id"]),
                    "budget_remaining": self.budget_remaining(row["id"]),
                    "setup_hint": setup_hint(row).replace("`", ""),
                }
            )
        return out

    # --------------------------------------------------------------- links
    def links(self, connector_id: str) -> list[dict]:
        rows = self.db.query(
            "SELECT l.*, s.snapshot_json, s.fetched_at, st.last_balance, st.last_balance_date, "
            "st.last_balance_date_reported, st.max_balance_date, "
            "st.last_asserted_date, st.last_asserted_balance, st.needs_reconciliation, st.delta, "
            "st.last_synced_at, st.last_window_end, st.balance_unreported, st.opening_stuck "
            "FROM account_links l LEFT JOIN staged_accounts s ON s.connector_id=l.connector_id AND s.external_id=l.external_id "
            "LEFT JOIN account_state st ON st.connector_id=l.connector_id AND st.external_id=l.external_id "
            "WHERE l.connector_id=? ORDER BY l.status, l.external_id",
            (connector_id,),
        )
        out = []
        conn = self.db.one("SELECT kind FROM connectors WHERE id=?", (connector_id,))
        kind = conn["kind"] if conn else ""
        flags = feed_warnings.unreviewed_counts(self.db, (jd.DUPLICATE_CODE, jd.MATCHES_DELETED_CODE))
        for r in rows:
            snap = json.loads(r.pop("snapshot_json") or "{}")
            if count := flags.get((connector_id, r["external_id"])):
                r["possible_duplicates"] = count
            if not r.get("opening_stuck"):
                r.pop("opening_stuck", None)
            pending = self.db.one(
                "SELECT COUNT(*) AS n FROM staged_txns WHERE connector_id=? AND external_id=? AND state='pending'",
                (connector_id, r["external_id"]),
            )
            r["assert_balance"] = bool(r["assert_balance"])
            r["needs_reconciliation"] = bool(r.get("needs_reconciliation"))
            r["last_balance_date_reported"] = (
                bool(r["last_balance_date_reported"]) if r["last_balance_date_reported"] is not None else None
            )
            r["freshness"] = freshness_state(
                kind,
                r.get("last_balance_date"),
                r.get("max_balance_date"),
                self.ctx.ledger.today,
                self.ctx.settings.feed_stale_days,
                r["last_balance_date_reported"],
            )
            r["stale_after_days"] = self.ctx.settings.feed_stale_days.get(kind, 7)
            r["chain_lag"] = chain_lag(snap.get("chain_tip"), self.ctx.settings.bitcoin_tip_max_age_hours)
            r["last_check_matches_report"] = (
                r.get("last_asserted_date") == r.get("last_balance_date")
                and r.get("last_asserted_balance") is not None
                and r.get("last_balance") is not None
                and Decimal(r["last_asserted_balance"])
                == jd.round_balance(Decimal(r["last_balance"]), snap.get("currency") or "USD")
                and not r.get("balance_unreported")
            )
            # An undated report and a difference from an older dated one don't add up to a book balance (#198).
            if (
                r.get("last_balance") is not None
                and r.get("delta") is not None
                and r["last_balance_date_reported"] is not False
            ):
                r["book_balance_at_last_refresh"] = str(Decimal(r["last_balance"]) - Decimal(r["delta"]))
            r["external"] = snap
            r["pending_count"] = int(pending["n"]) if pending else 0
            out.append(r)
        return out

    @assignment_guard
    def set_link(self, connector_id: str, external_id: str, **kwargs) -> dict:
        return self._set_link(connector_id, external_id, **kwargs)

    def _set_link(
        self,
        connector_id: str,
        external_id: str,
        *,
        ledger_account: str | None = None,
        book_id: str | None = None,
        status: str | None = None,
        assert_balance: bool | None = None,
        history_start: str | None = None,
        valuation_account: str | None = None,
        confirm_pending: str | None = None,
    ) -> dict:
        """`valuation_account`: None = unchanged, "" = clear, else the account that absorbs market-value changes.
        `confirm_pending`: the fingerprint of `pending_upload_preview` a person reviewed (see `_check_pending`)."""
        row = self.db.one(
            "SELECT * FROM account_links WHERE connector_id=? AND external_id=?", (connector_id, external_id)
        )
        if not row:
            raise ApiError("not_found", f"unknown external account {external_id!r} for {connector_id!r}", 404)
        if self.allowed_book_ids is not None and any(
            row[key] and row[key] not in self.allowed_book_ids for key in ("book_id", "written_book_id")
        ):
            raise ApiError("forbidden", "account is outside this agent connection's scope", 403)
        if status is None:
            status = "mapped" if ledger_account else row["status"]
        if status not in ("unmapped", "mapped", "ignored"):
            raise ApiError("validation", "status must be unmapped, mapped or ignored", 422)
        acct = (ledger_account or row["ledger_account"] or "").strip() or None
        destination = self.ctx.for_book(
            book_id if book_id is not None else (self.ctx.book_id if self is not self._root else None)
        )
        book_id = destination.book_id
        if row["book_id"]:
            self._recover_book(self.ctx.for_book(row["book_id"]), connector_id)
        row = self.db.one(
            "SELECT * FROM account_links WHERE connector_id=? AND external_id=?", (connector_id, external_id)
        )
        if row["written_book_id"] and (row["written_book_id"] != book_id or row["written_account"] != acct):
            raise ApiError(
                "conflict",
                "This account has journal history; its destination book and ledger account cannot change, even after unlinking",
                409,
            )
        declared = set(destination.ledger.account_names(declared_only=True))
        if status == "mapped":
            if not acct:
                raise ApiError("validation", "ledger_account is required to map an account", 422)
            if declared and acct not in declared:
                raise ApiError(
                    "validation", f"{acct!r} is not a declared account; declare it first (accounts.journal)", 422
                )
        if history_start:
            # Canonical form, so saved dates compare correctly ("20260101" and "2026-W01-1" parse too).
            history_start = dt.date.fromisoformat(history_start).isoformat()
        if valuation_account is None:
            valuation = row.get("valuation_account") or None
        else:
            valuation = valuation_account.strip() or None
        if valuation:
            if declared and valuation not in declared:
                raise ApiError("validation", f"{valuation!r} is not a declared account; declare it first", 422)
            if valuation == acct:
                raise ApiError("validation", "the valuation account must differ from the linked account", 422)
            checking = bool(row["assert_balance"]) if assert_balance is None else assert_balance
            if not checking:
                raise ApiError("validation", "booking market-value changes requires balance checking", 422)
        if status == "mapped":
            # history_start: None keeps the saved date, "" clears it (see the UPDATE below).
            old_start = row["history_start"] or None
            new_start = old_start if history_start is None else (history_start or None)
            moved = row["status"] != "mapped" or row["book_id"] != book_id or row["ledger_account"] != acct
            widened = new_start != old_start and (
                new_start is None or (old_start is not None and new_start < old_start)
            )
            days = getattr(self._connector_class(connector_id), "default_history_days", None)
            if days is not None and moved and new_start is None and not row["written_book_id"]:
                # A kind that starts at the link (Stripe) records that start on the link: later refreshes overlap
                # backwards, and rows from before the link are already inside the opening balance.
                # One day earlier than asked: feeds date rows in UTC, which can be a day behind the server's date.
                # Rows before the link are fetched by the first sync and subtracted from its opening, so this is safe.
                start = destination.ledger.today - dt.timedelta(days=days + 1)
                history_start = new_start = start.isoformat()
            if moved or widened:
                self._check_pending(connector_id, external_id, acct, book_id, new_start, confirm_pending)
            # Accounts the feed's entries post to besides the linked one (Stripe's clearing and fee accounts):
            # declared in the destination book now, or hledger's strict check would refuse the first import.
            extra = self._required_accounts(connector_id)
            # A loose single-file book permits undeclared accounts. Declarations there would unexpectedly make
            # unrelated accounts strict, so only declare connector accounts in strict multi-file books.
            if extra and destination.ledger.strict_accounts:
                cls = self._connector_class(connector_id)
                typed = getattr(cls, "required_account_types", None)
                if typed:
                    destination.writer.declare_accounts(extra, types=typed(self.config(connector_id), connector_id))
                else:
                    add_accounts(destination, extra)
        self.db.execute(
            "UPDATE account_links SET book_id=?, ledger_account=?, status=?, assert_balance=COALESCE(?, assert_balance), "
            "history_start=COALESCE(?, history_start), valuation_account=? WHERE connector_id=? AND external_id=?",
            (
                book_id,
                acct,
                status,
                None if assert_balance is None else int(assert_balance),
                history_start,
                valuation,
                connector_id,
                external_id,
            ),
        )
        if row["book_id"] != book_id or row["ledger_account"] != acct:
            self.db.execute(
                "UPDATE account_state SET last_window_end=NULL, last_asserted_date=NULL, last_asserted_balance=NULL, needs_reconciliation=0, delta=NULL, max_balance_date=NULL, dated_balance=NULL, dated_balance_date=NULL WHERE connector_id=? AND external_id=?",
                (connector_id, external_id),
            )
        elif row["status"] != "mapped" and status == "mapped":
            self.db.execute(
                "UPDATE account_state SET max_balance_date=NULL WHERE connector_id=? AND external_id=?",
                (connector_id, external_id),
            )
        return next(link for link in self.links(connector_id) if link["external_id"] == external_id)

    def pending_upload_preview(
        self,
        connector_id: str,
        external_id: str,
        *,
        ledger_account: str,
        book_id: str | None = None,
        history_start: str | None = None,
    ) -> dict | None:
        """What linking a manual account would import from statement files already in its folder: rows the
        destination book has not imported yet, and how many look like rows another import already wrote to
        `ledger_account`. None when nothing would be imported. Uploads only sit in a folder unimported after the
        account was unlinked, so a link must not pick them up unseen (#161)."""
        if connector_id != MANUAL_ID:
            return None
        book_id = book_id or self.ctx.book_id
        folder = self.inbox_dir(MANUAL_ID) / external_id
        files = sorted(p.name for p in folder.glob("*.csv") if p.name != csvrules.BALANCES_FILE)
        if not files:
            return None
        preview: dict = {"files": files, "ledger_account": ledger_account, "book_id": book_id}
        try:
            reader = FiledropConnector(MANUAL_ID, config={"dir": str(folder.parent)})
            account, _ = reader._account(folder, [], self.ctx.ledger.today)
        except (ConnectorError, LedgerError, OSError) as e:
            # Unreadable files would fail the refresh anyway; still nobody has seen what they hold.
            preview.update(rows=None, error=str(e))
            preview["fingerprint"] = hashlib.sha256(json.dumps(preview, sort_keys=True).encode()).hexdigest()
            return preview
        start = dt.date.fromisoformat(history_start) if history_start else None
        index = {
            r["ext_txn_id"]
            for r in self.db.query(
                "SELECT ext_txn_id FROM imported_txns WHERE connector_id=? AND book_id=?", (MANUAL_ID, book_id)
            )
        }
        rows = [
            t
            for t in (account.transactions if account else [])
            if not t.pending and (not start or t.posted >= start) and jd.ext_id(MANUAL_ID, t.id) not in index
        ]
        if not rows:
            return None
        delta = jd.build_delta(
            MANUAL_ID,
            Snapshot(
                connector_id=MANUAL_ID,
                fetched_at=dt.datetime.now(dt.UTC),
                accounts=[account.model_copy(update={"transactions": rows})],
            ),
            {external_id: {"status": "mapped", "ledger_account": ledger_account, "assert_balance": 0}},
            index,
            self.ctx.for_book(book_id).ledger,
            run_id=None,
            deleted=self._deleted_imports(MANUAL_ID, book_id),
        )
        rows = delta.plans[0].new_txns
        if not rows:
            return None
        preview.update(
            rows=len(rows),
            ids=sorted(t.id for t in rows),
            date_start=min(t.posted for t in rows).isoformat(),
            date_end=max(t.posted for t in rows).isoformat(),
            total=str(sum((t.amount for t in rows), Decimal(0))),
            currency=account.currency,
            possible_duplicates=delta.plans[0].possible_duplicates,
        )
        preview["fingerprint"] = hashlib.sha256(json.dumps(preview, sort_keys=True).encode()).hexdigest()
        del preview["ids"]
        return preview

    def _deleted_imports(self, connector_id: str, book_id: str) -> dict[str, dict]:
        return {
            r["ext_txn_id"]: r
            for r in self.db.query(
                "SELECT * FROM deleted_imports WHERE connector_id=? AND book_id=? ORDER BY ext_txn_id",
                (connector_id, book_id),
            )
        }

    def _import_sources(self, connector_id: str, book_id: str) -> dict[str, dict]:
        return {
            r["ext_txn_id"]: r
            for r in self.db.query(
                "SELECT * FROM import_sources WHERE connector_id=? AND book_id=?",
                (connector_id, book_id),
            )
        }

    def _discount_deleted_rows(self, connector_id: str, snapshot: Snapshot) -> Snapshot:
        """A balance derived from the files counts rows someone deleted, which would flag a correct book forever.
        A statement balance in balances.csv is independent evidence and stands."""
        accounts = []
        for acct in snapshot.accounts:
            link = self.db.one(
                "SELECT book_id FROM account_links WHERE connector_id=? AND external_id=? AND status='mapped'",
                (connector_id, acct.id),
            )
            deleted = self._deleted_imports(connector_id, link["book_id"]) if link and not acct.balance_history else {}
            if deleted:
                ledger = self.ctx.for_book(link["book_id"]).ledger
                live = {t.tags.get("ext_id") for t in ledger.transactions("tag:ext_id")}
                acct = jd.without_deleted_rows(connector_id, acct, {k: v for k, v in deleted.items() if k not in live})
            accounts.append(acct)
        return snapshot.model_copy(update={"accounts": accounts})

    def _check_pending(self, connector_id, external_id, ledger_account, book_id, history_start, confirm) -> None:
        """Refuse a link change that would import rows nobody has seen. `history_start` is the effective date."""
        preview = self.pending_upload_preview(
            connector_id, external_id, ledger_account=ledger_account, book_id=book_id, history_start=history_start
        )
        if preview is None or confirm == preview["fingerprint"]:
            return
        if preview["rows"] is None:
            found = f"Statement files in this account's folder could not be read ({preview['error']})."
        else:
            found = (
                f"{preview['rows']} statement row{'s' * (preview['rows'] != 1)} from {len(preview['files'])} "
                f"file{'s' * (len(preview['files']) != 1)} already in this "
                f"account's folder ({preview['date_start']} to {preview['date_end']}, net "
                f"{jd.money(Decimal(preview['total']), preview['currency'])}) would be imported into {ledger_account} "
                "on the next refresh."
            )
            if preview["possible_duplicates"]:
                found += f" {preview['possible_duplicates']} look like transactions already there."
        again = "They changed since they were reviewed. " if confirm else ""
        raise PendingUploads(
            f"{found} {again}Nothing was linked. Someone signed in to the browser must review these rows and confirm "
            "the link on Feeds.",
            preview,
        )

    # ---------------------------------------------------------------- runs
    def budget_remaining(self, connector_id: str) -> int:
        today = dt.datetime.now(dt.UTC).date().isoformat()
        row = self.db.one(
            "SELECT COUNT(*) AS n FROM sync_runs WHERE connector_id=? AND dry_run=0 AND status IN ('queued','running','done','partial','failed') AND started_at >= ?",
            (connector_id, today),
        )
        return max(0, self.ctx.settings.sync_daily_budget - int(row["n"] if row else 0))

    def get_run(self, run_id: int) -> dict | None:
        row = self.db.one(f"{RUN_SELECT} WHERE r.id=?", (run_id,))
        if not row:
            return None
        result = feed_warnings.overlay(self.db, _run_dict(row))
        result["books"] = self.db.query("SELECT * FROM book_sync_runs WHERE run_id=? ORDER BY book_id", (run_id,))
        return result

    def review_warnings(self, run_id: int, group_key: str, expected_fingerprint: str) -> dict:
        run = self.get_run(run_id)
        if not run:
            raise ApiError("not_found", "Sync run not found.", 404)
        with self.connection_lock(run["connector_id"]):
            feed_warnings.review(
                self.db,
                run["connector_id"],
                self.get_run(run_id),
                group_key,
                expected_fingerprint,
                self.allowed_book_ids,
            )
        return self.get_run(run_id)

    def list_runs(self, limit: int = 50, connector_id: str | None = None) -> list[dict]:
        if connector_id:
            rows = self.db.query(
                f"{RUN_SELECT} WHERE r.connector_id=? ORDER BY r.id DESC LIMIT ?", (connector_id, limit)
            )
        else:
            rows = self.db.query(f"{RUN_SELECT} ORDER BY r.id DESC LIMIT ?", (limit,))
        return [self.get_run(r["id"]) for r in rows]

    def run(self, connector_id: str, *, dry_run: bool = False, from_date: str | None = None, wait: bool = True) -> dict:
        if (
            not self.db.one("SELECT 1 FROM connectors WHERE id=?", (connector_id,))
            and connector_id not in self.factories
        ):
            raise ApiError("not_found", f"no connector {connector_id!r}", 404)
        with self._guard:
            if connector_id in self._active:
                raise ApiError(
                    "conflict",
                    f"a sync for {connector_id!r} is already running (run {self._active[connector_id]})",
                    409,
                )
            lock = self.connection_lock(connector_id)
            lock.__enter__()
            try:
                # Check while holding the same connection lock as assignment changes,
                # and retain it through execution so scope cannot change after approval.
                retirement.ensure_active(self, connector_id)
                self._ensure_feed_scope(connector_id)
                if not dry_run and self.budget_remaining(connector_id) <= 0:
                    raise ApiError(
                        "rate_limited", f"daily sync budget for {connector_id!r} is exhausted; try again tomorrow", 429
                    )
                cur = self.db.execute(
                    "INSERT INTO sync_runs(connector_id, started_at, status, dry_run) VALUES(?,?,?,?)",
                    (connector_id, _now(), "queued", int(dry_run)),
                )
                run_id = int(cur.lastrowid)
                self._active[connector_id] = run_id
                self._run_locks[connector_id] = lock
            except BaseException:
                lock.__exit__(None, None, None)
                raise
        if wait:
            return self._root._execute(run_id, connector_id, dry_run, from_date)
        threading.Thread(
            target=self._root._execute,
            args=(run_id, connector_id, dry_run, from_date),
            daemon=True,
            name=f"sync-{run_id}",
        ).start()
        return self.get_run(run_id)  # type: ignore[return-value]

    def _execute(self, run_id: int, connector_id: str, dry_run: bool, from_date: str | None) -> dict:
        preview = None
        import_accounts = set()
        outcome = None
        try:
            self.db.execute("UPDATE sync_runs SET status='running' WHERE id=?", (run_id,))
            connector = self.connector(connector_id)
            window, balances_only = self._window(connector_id, from_date)
            self.db.execute(
                "UPDATE sync_runs SET window_start=?, window_end=? WHERE id=?",
                (window.start.isoformat() if window else None, window.end.isoformat() if window else None, run_id),
            )
            if connector_id == MANUAL_ID:
                # Copy inputs under the file lock, then parse without it. Uploads accepted during
                # a slow fetch stay pending and cannot leak into this run or alter its balances.
                with tempfile.TemporaryDirectory(prefix="tally-statements-") as directory:
                    source_root = Path(directory)
                    with self.manual_files_lock(wait=True):
                        if not dry_run:
                            statement_imports.recover_files(self)
                        root = self.inbox_dir(MANUAL_ID)
                        for folder in root.iterdir() if root.is_dir() else ():
                            if folder.is_dir() and not folder.name.startswith("."):
                                shutil.copytree(folder, source_root / folder.name)
                        if not dry_run:
                            statement_imports.claim(self, run_id, source_root)
                    connector = copy.copy(connector)
                    connector.dir = source_root
                    snapshot = connector.fetch(window, balances_only=balances_only)
                    import_accounts = {a.id for a in snapshot.accounts}
            else:
                snapshot: Snapshot = connector.fetch(window, balances_only=balances_only)
            self.db.execute("UPDATE sync_runs SET requests_used=? WHERE id=?", (snapshot.requests_used, run_id))
            snapshot = self._discount_deleted_rows(connector_id, snapshot)
            self._stage(connector_id, snapshot)
            links = {link["external_id"]: link for link in self.links(connector_id)}
            destinations = sorted({link["book_id"] for link in links.values() if link["book_id"]})
            summaries, failures, warnings, previews = [], [], list(snapshot.errors), []
            caveats = []
            dismissed = feed_warnings.reviewed_ids(self.db, connector_id, jd.DUPLICATE_CODE)
            dismissed |= feed_warnings.reviewed_ids(self.db, connector_id, jd.MATCHES_DELETED_CODE)
            dismissed |= feed_warnings.reviewed_ids(self.db, connector_id, jd.SOURCE_CHANGED_CODE)
            new = skipped = successful = 0
            sha = None
            for book_id in destinations:
                self.db.execute(
                    "INSERT INTO book_sync_runs(run_id, book_id, status) VALUES(?,?,'running')", (run_id, book_id)
                )
                try:
                    context = self.ctx.for_book(book_id)
                    service = self.for_book(context)
                    # The journal is authoritative after a process exits between journal and index writes.
                    service._recover_book(context, connector_id)
                    index = {
                        r["ext_txn_id"]
                        for r in self.db.query(
                            "SELECT ext_txn_id FROM imported_txns WHERE connector_id=? AND book_id=?",
                            (connector_id, book_id),
                        )
                    }
                    selected = {key: link for key, link in links.items() if link["book_id"] == book_id}
                    portion = snapshot.model_copy(
                        update={"accounts": [a for a in snapshot.accounts if a.id in selected]}
                    )
                    delta = jd.build_delta(
                        connector_id,
                        portion,
                        selected,
                        index,
                        context.ledger,
                        run_id=run_id,
                        dismissed=dismissed,
                        deleted=self._deleted_imports(connector_id, book_id),
                        sources=self._import_sources(connector_id, book_id),
                        held_openings={
                            r["external_id"]: r["opening_stuck"]
                            for r in self.db.query(
                                "SELECT external_id, opening_stuck FROM account_state "
                                "WHERE connector_id=? AND opening_held=1",
                                (connector_id,),
                            )
                        },
                    )
                    book_summaries = [dict(p.summary(), book_id=book_id) for p in delta.plans]
                    for summary in book_summaries:
                        source = links[summary["external_id"]]
                        summary["freshness"] = source["freshness"]
                        summary["max_balance_date"] = source["max_balance_date"]
                        summary["stale_after_days"] = source["stale_after_days"]
                        if source["chain_lag"]:
                            summary["chain_tip"] = source["external"]["chain_tip"]
                            summary["chain_lag"] = source["chain_lag"]
                    count = sum(len(p.new_txns) for p in delta.plans)
                    skip = sum(p.skipped for p in delta.plans)
                    if dry_run:
                        previews.append(delta.preview)
                        sha = None
                    else:
                        sha, book_summaries = service._apply(
                            connector_id, run_id, portion, delta, book_summaries, window
                        )
                    summaries.extend(book_summaries)
                    new += count
                    skipped += skip
                    warnings.extend(delta.warnings)
                    caveats.extend(delta.caveats)
                    if not dry_run and getattr(self._connector_class(connector_id), "matches_transfers", False):
                        wallets = {
                            link["ledger_account"]: key
                            for key, link in selected.items()
                            if link["status"] == "mapped" and link["ledger_account"]
                        }
                        try:
                            caveats.extend(transfers.check(context.ledger, connector_id, wallets, context.ledger.today))
                        except Exception as e:  # noqa: BLE001 - the import is already committed; matching is advice
                            log.exception("transfer matching failed for %s in %s", connector_id, book_id)
                            warnings.append(f"{book_id}: payout matching skipped this time ({e})")
                    successful += 1
                    self.db.execute(
                        "UPDATE book_sync_runs SET status='done', txns_new=?, txns_skipped=?, git_sha=? WHERE run_id=? AND book_id=?",
                        (count, skip, sha, run_id, book_id),
                    )
                except Exception as e:
                    log.exception("Book %s failed in run %s", book_id, run_id)
                    failures.append(f"{book_id}: {e}")
                    self.db.execute(
                        "UPDATE book_sync_runs SET status='failed', error=? WHERE run_id=? AND book_id=?",
                        (str(e), run_id, book_id),
                    )
            outcome = ("partial" if successful else "failed") if failures else "done"
            # A recovered native deposit no longer belongs in the missing-history caveat.
            recovered_ids = {
                (r["book_id"], r["ext_txn_id"])
                for r in self.db.query(
                    "SELECT book_id, ext_txn_id FROM imported_txns WHERE connector_id=?", (connector_id,)
                )
            }
            snapshot_warnings = [
                w
                for w in snapshot.warnings
                if not (
                    w.code == "strike_deposit_date_missing"
                    and (links.get(w.external_account_id, {}).get("book_id"), f"{connector_id}:deposit:{w.item_id}")
                    in recovered_ids
                )
            ] + caveats
            groups = feed_warnings.reconcile(
                self.db,
                connector_id,
                run_id,
                snapshot_warnings,
                links,
                retain=not dry_run and not balances_only and not failures,
            )
            self.db.execute("UPDATE sync_runs SET warning_groups=? WHERE id=?", (json.dumps(groups), run_id))
            preview = "\n".join(previews) if dry_run else None
            self.db.execute(
                "UPDATE sync_runs SET txns_new=?, txns_skipped=?, accounts_json=?, error=?, warnings=?, git_sha=? WHERE id=?",
                (
                    new,
                    skipped,
                    json.dumps(
                        {
                            "accounts": summaries,
                            "unmapped": [a.summary() for a in snapshot.accounts if links[a.id]["status"] != "mapped"],
                        }
                    ),
                    "; ".join(failures) or None,
                    json.dumps(_dedupe(warnings)) if warnings else None,
                    sha if len(destinations) == 1 else None,
                    run_id,
                ),
            )
        except (ConnectorError, LedgerError, ApiError, OSError) as e:
            log.warning("sync %s run %s failed: %s", connector_id, run_id, e)
            outcome = "failed"
            self.db.execute("UPDATE sync_runs SET error=? WHERE id=?", (str(e), run_id))
        except Exception as e:  # noqa: BLE001
            log.exception("sync %s run %s crashed", connector_id, run_id)
            outcome = "failed"
            self.db.execute("UPDATE sync_runs SET error=? WHERE id=?", (f"{type(e).__name__}: {e}", run_id))
        finally:
            try:
                if connector_id == MANUAL_ID and not dry_run:
                    statement_imports.finish(self, run_id, import_accounts, outcome)
            finally:
                # Callers poll for a finished run and then act, so this process must not read it as finished while
                # it still holds the connection. Startup recovery in another process trusts the lock, so the status
                # is written first: the database lock keeps readers here out until the connection is free.
                with self._guard:
                    lock = self._run_locks.pop(connector_id, None)
                    try:
                        with self.db.lock:
                            try:
                                if outcome:
                                    self.db.execute(
                                        "UPDATE sync_runs SET status=?, finished_at=? WHERE id=?",
                                        (outcome, _now(), run_id),
                                    )
                            finally:
                                if lock:
                                    lock.__exit__(None, None, None)
                    finally:
                        self._active.pop(connector_id, None)
        run = self.get_run(run_id) or {}
        if preview is not None:
            run["preview"] = preview
        return run

    def _window(self, connector_id: str, from_date: str | None) -> tuple[DateWindow | None, bool]:
        today = self.ctx.ledger.today
        mapped = self.db.query("SELECT * FROM account_links WHERE connector_id=? AND status='mapped'", (connector_id,))
        if not mapped:
            return None, True  # discovery only: balances, no transaction history
        starts = []
        for link in mapped:
            if from_date:
                starts.append(dt.date.fromisoformat(from_date))
                continue
            st = self.db.one(
                "SELECT last_window_end FROM account_state WHERE connector_id=? AND external_id=?",
                (connector_id, link["external_id"]),
            )
            if st and st["last_window_end"]:
                days = getattr(self._connector_class(connector_id), "history_overlap_days", OVERLAP_DAYS)
                starts.append(dt.date.fromisoformat(st["last_window_end"]) - dt.timedelta(days=days))
            elif link["history_start"]:
                starts.append(dt.date.fromisoformat(link["history_start"]))
            else:
                days = getattr(self._connector_class(connector_id), "default_history_days", DEFAULT_HISTORY_DAYS)
                starts.append(today - dt.timedelta(days=days))
        return DateWindow(start=min(starts), end=today), False

    def _stage(self, connector_id: str, snapshot: Snapshot) -> None:
        now = _now()
        with self.db.transaction() as db:
            for acct in snapshot.accounts:
                db.execute(
                    "INSERT INTO account_links(connector_id, external_id, status, first_seen, last_seen) VALUES(?,?,'unmapped',?,?) "
                    "ON CONFLICT(connector_id, external_id) DO UPDATE SET last_seen=excluded.last_seen",
                    (connector_id, acct.id, now, now),
                )
                destination = db.execute(
                    "SELECT book_id, ledger_account FROM account_destinations WHERE connector_id=? AND external_id=?",
                    (connector_id, acct.id),
                ).fetchone()
                if destination:
                    db.execute(
                        "UPDATE account_links SET book_id=?, written_book_id=?, written_account=? "
                        "WHERE connector_id=? AND external_id=? AND written_book_id IS NULL",
                        (
                            destination["book_id"],
                            destination["book_id"],
                            destination["ledger_account"],
                            connector_id,
                            acct.id,
                        ),
                    )
                db.execute(
                    "INSERT INTO staged_accounts(connector_id, external_id, snapshot_json, fetched_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(connector_id, external_id) DO UPDATE SET snapshot_json=excluded.snapshot_json, fetched_at=excluded.fetched_at",
                    (connector_id, acct.id, json.dumps(acct.summary()), now),
                )
                db.execute("DELETE FROM staged_txns WHERE connector_id=? AND external_id=?", (connector_id, acct.id))
                for t in acct.transactions:
                    if t.pending:
                        db.execute(
                            "INSERT INTO staged_txns(connector_id, external_id, txn_id, txn_json, state, fetched_at) VALUES(?,?,?,?,'pending',?)",
                            (connector_id, acct.id, t.id, t.model_dump_json(), now),
                        )
                if not acct.balance_reported:
                    # What the source last reported stays on record, with its own date, for the checks that use it.
                    db.execute(
                        "INSERT INTO account_state(connector_id, external_id, balance_unreported, last_synced_at) "
                        "VALUES(?,?,1,?) ON CONFLICT(connector_id, external_id) DO UPDATE SET "
                        "balance_unreported=1, last_synced_at=excluded.last_synced_at",
                        (connector_id, acct.id, now),
                    )
                    continue
                db.execute(
                    "INSERT INTO account_state(connector_id, external_id, last_balance, last_balance_date, last_balance_date_reported, max_balance_date, dated_balance, dated_balance_date, last_synced_at) VALUES(?,?,?,?,?,?,?,?,?) "
                    "ON CONFLICT(connector_id, external_id) DO UPDATE SET last_balance=excluded.last_balance, "
                    "last_balance_date=excluded.last_balance_date, "
                    "last_balance_date_reported=excluded.last_balance_date_reported, "
                    "max_balance_date=CASE WHEN excluded.max_balance_date IS NULL THEN account_state.max_balance_date "
                    "ELSE MAX(COALESCE(account_state.max_balance_date, excluded.max_balance_date), excluded.max_balance_date) END, "
                    "dated_balance=COALESCE(excluded.dated_balance, account_state.dated_balance), "
                    "dated_balance_date=COALESCE(excluded.dated_balance_date, account_state.dated_balance_date), "
                    "balance_unreported=0, last_synced_at=excluded.last_synced_at",
                    (
                        connector_id,
                        acct.id,
                        str(acct.balance),
                        acct.balance_date.isoformat(),
                        int(acct.balance_date_reported),
                        acct.balance_date.isoformat() if acct.balance_date_reported else None,
                        str(acct.balance) if acct.balance_date_reported else None,
                        acct.balance_date.isoformat() if acct.balance_date_reported else None,
                        now,
                    ),
                )

    def _apply(
        self,
        connector_id: str,
        run_id: int,
        snapshot: Snapshot,
        delta: jd.Delta,
        summaries: list[dict],
        window: DateWindow | None,
    ):
        writer = self.ctx.writer
        ledger = self.ctx.ledger
        states: list[tuple[str, dict]] = []  # account_state updates, applied once the journal write is final
        # Committed before the journal write, because recovery can rebuild the index from tags but not these. A pairing
        # flags nothing until its row is in the book. Source rows stay pending until the write is final or recovery
        # finds their exact entries, so a write that never landed cannot replace what is known about a row.
        with self.db.transaction() as db:
            for deleted_id, new_id in delta.matches:
                db.execute(
                    "UPDATE deleted_imports SET matched_ext_id=? WHERE book_id=? AND connector_id=? AND ext_txn_id=?",
                    (new_id, self.ctx.book_id, connector_id, deleted_id),
                )
            # The opening's provenance is committed first for the same reason: the journal doesn't record it (#204).
            for plan in delta.plans:
                if plan.opening_held:
                    db.execute(
                        "UPDATE account_state SET opening_held=1, opening_stuck=? WHERE connector_id=? AND external_id=?",
                        (plan.opening_stuck, connector_id, plan.external_id),
                    )
                if plan.opening:
                    db.execute(
                        "UPDATE account_state SET opening_undated=? WHERE connector_id=? AND external_id=?",
                        (
                            None if plan.account.balance_date_reported else plan.opening_date.isoformat(),
                            connector_id,
                            plan.external_id,
                        ),
                    )
            feed = db.one("SELECT kind FROM connectors WHERE id=?", (connector_id,))
            if feed and feed["kind"] == "filedrop":
                for eid, row in delta.source_rows.items():
                    db.execute(
                        "INSERT INTO pending_import_sources(book_id,connector_id,ext_txn_id,posted,amount,currency,"
                        "journal_file,entry,base_id) VALUES(?,?,?,?,?,?,?,?,?)",
                        (self.ctx.book_id, connector_id, eid, *row),
                    )
        # Both steps run under one journal lock and stand or fall together. Imports landing without their
        # fresh assertions (a crash, or another connector's sync interleaving) would leave the journal
        # assertion-invalid for every connector, and the writer then rejects each one's repair forever (#4).
        with (
            self._rejected_write_discards_sources(connector_id, [p.external_id for p in delta.plans if p.opening]),
            writer.batch(f"sync({connector_id}): run {run_id}") as batch,
        ):
            # An agent may have imported a source ID after this sync planned its delta. Fail before
            # any write; the next sync recovers that ID and replans opening balances/counts correctly.
            existing_ids = {t.tags.get("ext_id") for t in ledger.transactions("tag:ext_id")}
            if existing_ids.intersection(eid for eid, _ in delta.imported):
                raise LedgerError("a transaction was imported while sync was planning; retry the sync")
            # 1. transactions (+ opening balances). The on-disk assertions belong to the previous run and
            # are regenerated in step 2; checking the imports against them would reject legitimate bank
            # data dated on/before that run's assertion date. Parse / balance / declared accounts still apply.
            batch.apply(delta.ops, check_assertions=False)
            # 2. balance assertions: compare bank vs ledger per account, assert the ones that agree, flag the rest
            assertions: list[dict] = []
            by_ext = {p.external_id: p for p in delta.plans}
            for link in self.db.query(
                "SELECT * FROM account_links WHERE connector_id=? AND status='mapped' AND book_id=?",
                (connector_id, self.ctx.book_id),
            ):
                st = (
                    self.db.one(
                        "SELECT * FROM account_state WHERE connector_id=? AND external_id=?",
                        (connector_id, link["external_id"]),
                    )
                    or {}
                )
                plan = by_ext.get(link["external_id"])
                if plan is None:
                    if st.get("last_asserted_date") and link["assert_balance"]:
                        assertions.append(
                            {
                                "ledger_account": link["ledger_account"],
                                "name": st.get("name") or link["ledger_account"],
                                "date": st["last_asserted_date"],
                                "balance": st["last_asserted_balance"],
                                "currency": self._staged_currency(connector_id, link["external_id"]),
                            }
                        )
                    continue
                acct = plan.account
                # The opening may have been edited to another date, and where it is now is what a balance must cover.
                if st.get("opening_undated"):
                    oid = jd.opening_id(connector_id, plan.external_id)
                    st["opening_undated"] = (
                        jd.opening_effect_date(ledger, oid, plan.ledger_account) or st["opening_undated"]
                    )
                ledger_bal = jd.ledger_balance(ledger, plan.ledger_account, acct.currency, as_of=acct.balance_date)
                bank_bal = jd.round_balance(Decimal(acct.balance), acct.currency)
                delta_amt = bank_bal - ledger_bal if acct.balance_reported else Decimal(0)
                summary = next(s for s in summaries if s["external_id"] == plan.external_id)
                summary["ledger_balance"] = str(ledger_bal)
                # A first sync with no source date still seeds the opening, or a later dated run could never add one
                # once rows exist. The figure may be old, so that stays visible until a dated balance on or after the
                # opening agrees: an earlier one says nothing about it (#204).
                if st.get("opening_undated"):
                    summary["opening_undated"] = True
                if not plan.assert_balance:
                    summary["reconciled"] = None
                    summary["balance_check_off"] = True
                    if delta_amt != 0:
                        summary["delta"] = str(delta_amt)
                    states.append((plan.external_id, {"needs": False, "delta": str(delta_amt) if delta_amt else None}))
                    continue
                if not acct.balance_date_reported:
                    # Dating this balance today could pin an old figure in the journal (#198). What the source last
                    # dated is still evidence: it stays asserted while the books meet it, and flagged while they don't.
                    summary["balance_unverified"] = True
                    if not acct.balance_reported:
                        summary["balance_unreported"] = True
                    if delta_amt != 0:
                        summary["delta"] = str(delta_amt)
                    state = {"needs": bool(st.get("needs_reconciliation")), "delta": st.get("delta")}
                    if check := jd.dated_check(st):
                        check_date, check_balance = check
                        held = jd.round_balance(Decimal(check_balance), acct.currency)
                        booked = jd.ledger_balance(
                            ledger, plan.ledger_account, acct.currency, as_of=dt.date.fromisoformat(check_date)
                        )
                        if booked == held:
                            assertions.append(
                                {
                                    "ledger_account": plan.ledger_account,
                                    "name": f"{acct.institution} {acct.name}",
                                    "date": check_date,
                                    "balance": str(held),
                                    "currency": acct.currency,
                                }
                            )
                            state = {"needs": False, "delta": None, "asserted": (check_date, str(held))}
                            if jd.confirms_opening(st, check_date):
                                state["opening_confirmed"] = True
                                summary.pop("opening_undated", None)
                        else:
                            state = {"needs": True, "delta": str(held - booked)}
                            summary["dated_check"] = {
                                "date": check_date,
                                "balance": str(held),
                                "ledger_balance": str(booked),
                                "delta": str(held - booked),
                            }
                    states.append((plan.external_id, state))
                    continue
                if delta_amt == 0:
                    assertions.append(
                        {
                            "ledger_account": plan.ledger_account,
                            "name": f"{acct.institution} {acct.name}",
                            "date": acct.balance_date.isoformat(),
                            "balance": str(bank_bal),
                            "currency": acct.currency,
                        }
                    )
                    # Duplicates can make the books agree with a stale statement: the assertion is still true, but
                    # never call that reconciled. Only the run that wrote such rows asks for attention; every later
                    # run keeps warning until they are removed (#161). A changed source row can leave the total
                    # right with a row wrong, and asks for attention until someone reviews it (#212).
                    summary["reconciled"] = not (plan.possible_duplicates or plan.source_changed or plan.opening_stuck)
                    asserted = (acct.balance_date.isoformat(), str(bank_bal))
                    needs = bool(plan.new_duplicates or plan.source_changed or plan.opening_stuck)
                    state = {"needs": needs, "delta": None, "asserted": asserted}
                    if jd.confirms_opening(st, asserted[0]):
                        state["opening_confirmed"] = True
                        summary.pop("opening_undated", None)
                    states.append((plan.external_id, state))
                else:
                    summary["reconciled"] = False
                    summary["delta"] = str(delta_amt)
                    states.append((plan.external_id, {"needs": True, "delta": str(delta_amt)}))
            f = jd.assertions_file(connector_id)
            text = jd.render_assertions(connector_id, assertions, run_id)
            current = ledger.journal_dir / f
            if (assertions or current.exists()) and (
                not current.exists() or current.read_text(encoding="utf-8") != text
            ):
                batch.apply([Replace(f, text)])  # full check: new txns + fresh assertions as a whole
        # The journal is final: only now may the index and the reconciliation state reflect it.
        now = _now()
        with self.db.transaction() as db:
            for eid, f in delta.imported:
                db.execute(
                    "INSERT OR IGNORE INTO imported_txns(connector_id, ext_txn_id, journal_file, run_id, imported_at, book_id) VALUES(?,?,?,?,?,?)",
                    (connector_id, eid, f, run_id, now, self.ctx.book_id),
                )
            db.execute(
                "INSERT OR REPLACE INTO import_sources(book_id,connector_id,ext_txn_id,posted,amount,currency,base_id) "
                "SELECT book_id,connector_id,ext_txn_id,posted,amount,currency,base_id FROM pending_import_sources "
                "WHERE book_id=? AND connector_id=?",
                (self.ctx.book_id, connector_id),
            )
            db.execute(
                "DELETE FROM pending_import_sources WHERE book_id=? AND connector_id=?",
                (self.ctx.book_id, connector_id),
            )
        for plan in delta.plans:
            if (
                plan.new_txns
                or plan.opening
                or plan.valuations
                or any(a["ledger_account"] == plan.ledger_account for a in assertions)
            ):
                self.db.execute(
                    "UPDATE account_links SET written_book_id=?, written_account=? WHERE connector_id=? AND external_id=?",
                    (self.ctx.book_id, plan.ledger_account, connector_id, plan.external_id),
                )
        for external_id, state in states:
            self._set_state(connector_id, external_id, window=window, **state)
        for plan in delta.plans:
            if not plan.opening_held:
                self.db.execute(
                    "UPDATE account_state SET opening_held=0, opening_stuck=NULL WHERE connector_id=? AND external_id=?",
                    (connector_id, plan.external_id),
                )
        return batch.result.commit, summaries

    @contextmanager
    def _rejected_write_discards_sources(self, connector_id: str, seeded: list[str]):
        try:
            yield
        except Exception:  # the batch restored the journal
            self.db.execute(
                "DELETE FROM pending_import_sources WHERE book_id=? AND connector_id=?",
                (self.ctx.book_id, connector_id),
            )
            for external_id in seeded:
                self.db.execute(
                    "UPDATE account_state SET opening_undated=NULL WHERE connector_id=? AND external_id=?",
                    (connector_id, external_id),
                )
            raise

    def _set_state(
        self,
        connector_id,
        external_id,
        *,
        needs: bool,
        delta: str | None,
        window: DateWindow | None,
        asserted: tuple[str, str] | None = None,
        opening_confirmed: bool = False,
    ):
        self.db.execute(
            "UPDATE account_state SET needs_reconciliation=?, delta=?, last_window_end=COALESCE(?, last_window_end), "
            "last_asserted_date=COALESCE(?, last_asserted_date), last_asserted_balance=COALESCE(?, last_asserted_balance), "
            "opening_undated=CASE WHEN ? THEN NULL ELSE opening_undated END "
            "WHERE connector_id=? AND external_id=?",
            (
                int(needs),
                delta,
                window.end.isoformat() if window else None,
                asserted[0] if asserted else None,
                asserted[1] if asserted else None,
                int(opening_confirmed),
                connector_id,
                external_id,
            ),
        )

    def _staged_currency(self, connector_id: str, external_id: str) -> str:
        row = self.db.one(
            "SELECT snapshot_json FROM staged_accounts WHERE connector_id=? AND external_id=?",
            (connector_id, external_id),
        )
        if row:
            try:
                return json.loads(row["snapshot_json"]).get("currency") or "USD"
            except (ValueError, AttributeError):
                pass
        return "USD"

    def balance_mismatches(self) -> tuple[list[str], list[str], list[str]]:
        """Compare feed balances with the current journal for this book."""
        rows = self.db.query(
            "SELECT l.connector_id, l.external_id, l.ledger_account, l.assert_balance, "
            "st.last_balance, st.last_balance_date, st.last_balance_date_reported, st.last_window_end, "
            "st.dated_balance, st.dated_balance_date, st.last_asserted_balance, st.last_asserted_date, "
            "st.needs_reconciliation, st.delta, st.opening_undated, st.balance_unreported "
            "FROM account_links l JOIN account_state st "
            "ON st.connector_id=l.connector_id AND st.external_id=l.external_id "
            "WHERE l.book_id=? AND l.status='mapped' "
            "AND ((st.last_balance IS NOT NULL AND st.last_balance_date IS NOT NULL) OR st.balance_unreported=1) "
            "ORDER BY l.connector_id, l.external_id",
            (self.ctx.book_id,),
        )
        errors, warnings, notices = [], [], []
        active = {
            row["connector_id"]
            for row in self.db.query("SELECT connector_id FROM sync_runs WHERE status IN ('queued','running')")
        }
        for row in rows:
            if row["balance_unreported"] and row["assert_balance"] and row["last_window_end"] is not None:
                warnings.append(
                    f"{row['ledger_account']} ({row['connector_id']}/{row['external_id']}): "
                    "the feed reported no balance on its last refresh, so the book was not checked against one"
                )
            if row["last_balance"] is None or row["last_balance_date"] is None:
                continue
            currency = self._staged_currency(row["connector_id"], row["external_id"])
            date = dt.date.fromisoformat(row["last_balance_date"])
            reported = jd.round_balance(Decimal(row["last_balance"]), currency)
            booked = jd.ledger_balance(self.ctx.ledger, row["ledger_account"], currency, as_of=date)
            undated = row["last_balance_date_reported"] == 0
            pending = row["connector_id"] in active or row["last_window_end"] is None

            if row["opening_undated"] and not pending:
                warnings.append(
                    f"{row['ledger_account']} ({row['connector_id']}/{row['external_id']}): "
                    "the opening balance came from a feed balance with no date, so it may be out of date"
                )
            if booked != reported:
                note = _balance_difference(row, currency, date, reported, booked)
                if pending:
                    notices.append(f"{note}; not yet synced to this book")
                elif undated:
                    # The date is a stand-in, so an old balance can't count as a difference in the book (#198).
                    warnings.append(f"{note}; the feed gave no date for this balance")
                else:
                    (errors if row["assert_balance"] else warnings).append(note)
            if undated and row["assert_balance"] and not pending:
                # The undated figure says nothing about what the source last dated, which still has to hold.
                if check := jd.dated_check(row):
                    when = dt.date.fromisoformat(check[0])
                    source = jd.round_balance(Decimal(check[1]), currency)
                    book = jd.ledger_balance(self.ctx.ledger, row["ledger_account"], currency, as_of=when)
                    if book != source:
                        errors.append(_balance_difference(row, currency, when, source, book))
                elif row["needs_reconciliation"] and row["delta"]:
                    errors.append(
                        f"{row['ledger_account']} ({row['connector_id']}/{row['external_id']}): "
                        f"an earlier feed balance differed from the book by {jd.money(Decimal(row['delta']), currency)}"
                    )
        # A summed balance always matches the book, so only the flag itself can say the book may hold rows twice (#240).
        flags = feed_warnings.unreviewed_counts(self.db, (jd.DUPLICATE_CODE, jd.MATCHES_DELETED_CODE))
        if flags:
            for row in self.db.query(
                "SELECT connector_id, external_id, ledger_account FROM account_links "
                "WHERE book_id=? AND status='mapped' ORDER BY connector_id, external_id",
                (self.ctx.book_id,),
            ):
                if count := flags.get((row["connector_id"], row["external_id"])):
                    errors.append(
                        f"{row['ledger_account']} ({row['connector_id']}/{row['external_id']}): POSSIBLE DUPLICATES: "
                        f"the last sync flagged {count} row(s) that may be in the book twice, so this account is not "
                        "reconciled and its balance may be too high or too low. A signed-in person can delete the "
                        "duplicates or mark them reviewed on the Sync page"
                    )
        # Reviewing the flag doesn't write the opening, and the difference may be what a person's edit left (#240).
        errors.extend(
            f"{row['opening_stuck']} ({row['connector_id']}/{row['external_id']}, as of the last sync)"
            for row in self.db.query(
                "SELECT st.connector_id, st.external_id, st.opening_stuck FROM account_state st "
                "JOIN account_links l ON l.connector_id=st.connector_id AND l.external_id=st.external_id "
                "WHERE l.book_id=? AND l.status='mapped' AND st.opening_held=1 AND st.opening_stuck IS NOT NULL "
                "ORDER BY st.connector_id, st.external_id",
                (self.ctx.book_id,),
            )
        )
        return errors, warnings, notices

    # ------------------------------------------------------------ the tool
    def refresh_by_account(self, account: str, *, run_view: Callable[[dict], dict | None] | None = None) -> str:
        q = account.strip().lower()
        links = self.db.query(
            "SELECT * FROM account_links WHERE status='mapped' AND book_id=? ORDER BY connector_id, ledger_account",
            (self.ctx.book_id,),
        )
        if q:
            links = [link for link in links if q in (link["ledger_account"] or "").lower()]
        if not links:
            names = [
                link["ledger_account"]
                for link in self.db.query(
                    "SELECT ledger_account FROM account_links WHERE status='mapped' AND book_id=?", (self.ctx.book_id,)
                )
            ]
            if not names:
                return "ERROR: no accounts are linked to a connector yet. Link accounts in the tally web UI first."
            return f"ERROR: no linked account matches '{account}'. Linked accounts: {', '.join(names)}"
        wanted = {(link["connector_id"], link["external_id"]): link["ledger_account"] for link in links}
        lines = []
        for connector_id in sorted({c for c, _ in wanted}):
            kind = self.db.one("SELECT kind FROM connectors WHERE id=?", (connector_id,))
            said = feed_words(kind["kind"] if kind else None)  # a wallet is never "the bank" (#160)
            try:
                run = self.run(connector_id, wait=True)
                if run_view is not None:
                    run = run_view(run)
                    if run is None:
                        lines.append(f"{connector_id}: ERROR: run not found")
                        continue
            except ApiError as e:
                lines.append(f"{connector_id}: ERROR: {e.message}")
                continue
            if run["status"] not in ("done", "partial"):
                lines.append(f"{connector_id}: ERROR: sync failed: {run.get('error')}")
                if note := _reauth_note(run):
                    lines.append(f"{connector_id}: {note}")
                continue
            if run["status"] == "partial":
                lines.append(f"{connector_id}: PARTIAL SUCCESS: {run.get('error')}")
            for s in (run.get("accounts") or {}).get("accounts", []):
                if (connector_id, s["external_id"]) not in wanted:
                    continue
                line = f"{s['ledger_account']} ({s['name']}): {s['new']} new transaction(s) imported"
                if s.get("pending"):
                    line += f", {s['pending']} pending (not yet posted)"
                cur = s.get("currency") or "USD"
                if s.get("balance") is not None:
                    line += f"; {said['balance']} balance {jd.money(Decimal(s['balance']), cur)}"
                if not s.get("balance_unverified"):
                    line += f" as of {s['balance_date']}"
                if (s.get("chain_lag") or {}).get("state") == "behind":
                    line += (
                        f". NODE BEHIND: {node_lag_text(s['chain_lag'])}, so this balance may miss recent transactions. "
                        "Check that Bitcoin Core has peers and is advancing"
                    )
                elif (s.get("chain_lag") or {}).get("state") == "unknown":
                    line += ". Chain tip not checked: the node did not report its newest block's time"
                if s.get("possible_duplicates"):
                    line += (
                        f". POSSIBLE DUPLICATES: {s['possible_duplicates']} row(s) match transactions another import "
                        f"wrote to this account or rows deleted from it; ledger shows {jd.money(Decimal(s['ledger_balance']), cur)}. Check them "
                        "before trusting the balance"
                    )
                if s.get("deleted_held"):
                    line += f". {s['deleted_held']} deleted row(s) are still in the source and were not imported again"
                if changed := s.get("source_changed"):
                    more = f"; and {len(changed) - 5} more" if len(changed) > 5 else ""
                    line += f". SOURCE CHANGED, not applied by sync: {'; '.join(changed[:5])}{more}"
                if s.get("opening_undated"):
                    line += (
                        f". OPENING BALANCE NOT CONFIRMED: it came from a balance {said['source']} gave no date for. "
                        "If that figure was old, correct the opening entry"
                    )
                if s.get("reconciled") is False and Decimal(s.get("delta") or 0):
                    line += f". NEEDS RECONCILIATION: ledger shows {jd.money(Decimal(s['ledger_balance']), cur)}, {said['balance']} reports {jd.money(Decimal(s['balance']), cur)} (difference {jd.money(Decimal(s['delta']), cur)})"
                elif s.get("balance_unverified"):
                    reason = "reported no balance" if s.get("balance_unreported") else "gave no date"
                    line += f"; balance not checked because {said['source']} {reason}"
                    if s.get("delta"):
                        line += f": ledger shows {jd.money(Decimal(s['ledger_balance']), cur)}, {said['balance']} reports {jd.money(Decimal(s['balance']), cur)}"
                    if check := s.get("dated_check"):
                        line += f". NEEDS RECONCILIATION: on {check['date']} ledger shows {jd.money(Decimal(check['ledger_balance']), cur)}, {said['balance']} reported {jd.money(Decimal(check['balance']), cur)} (difference {jd.money(Decimal(check['delta']), cur)})"
                elif s.get("balance_check_off"):
                    line += "; balance checking is off"
                    if s.get("delta"):
                        line += f": ledger shows {jd.money(Decimal(s['ledger_balance']), cur)}, {said['balance']} reports {jd.money(Decimal(s['balance']), cur)} (difference {jd.money(Decimal(s['delta']), cur)})"
                elif s.get("reconciled"):
                    line += f"; ledger matches {said['source']}"
                lines.append(line)
            for warning in run.get("warnings") or []:
                lines.append(f"{connector_id}: warning: {warning}")
            if note := _reauth_note(run):
                lines.append(f"{connector_id}: {note}")
        if any(int(s.get("new", 0)) for r in [] for s in r):
            pass
        lines.append("New transactions are posted to equity:unclassified until categorized.") if any(
            "new transaction" in line and not line.startswith("ERROR") and " 0 new" not in line for line in lines
        ) else None
        return "\n".join(lines)

    # --------------------------------------------------------------- index
    def _recover_book(self, context: AppContext, connector_id: str | None = None) -> int:
        """Reconcile one journal's tags and assertions with import indexes and permanent mapping ownership."""
        transactions = context.ledger.transactions("tag:ext_id")
        links = self.db.query("SELECT * FROM account_links WHERE book_id=?", (context.book_id,))
        n = 0
        with self.db.transaction() as db:
            for txn in transactions:
                eid = txn.tags.get("ext_id")
                if not eid:
                    continue
                conn = txn.tags.get("connector") or eid.split(":", 1)[0]
                if connector_id and conn != connector_id:
                    continue
                db.execute(
                    "INSERT OR IGNORE INTO imported_txns(connector_id, ext_txn_id, journal_file, run_id, imported_at, book_id) VALUES(?,?,?,?,?,?)",
                    (conn, eid, jd.txn_file(conn, dt.date.fromisoformat(txn.date)), None, _now(), context.book_id),
                )
                postings = {p.account for p in txn.postings}
                for link in links:
                    if (
                        link["ledger_account"]
                        and not link["written_book_id"]
                        and link["connector_id"] == conn
                        and (
                            link["ledger_account"] in postings
                            or eid == jd.opening_id(conn, link["external_id"])
                            or eid.startswith(f"{conn}:valuation:{link['external_id']}:")
                        )
                    ):
                        db.execute(
                            "UPDATE account_links SET written_book_id=?, written_account=? WHERE connector_id=? AND external_id=?",
                            (context.book_id, link["ledger_account"], conn, link["external_id"]),
                        )
                n += 1
            ids = {txn.tags.get("ext_id") for txn in transactions}
            self._settle_pending_sources(db, context, connector_id, ids)
            # Assertions can be the first write, including a zero opening balance.
            for link in links:
                if connector_id and link["connector_id"] != connector_id:
                    continue
                path = context.ledger.journal_dir / jd.assertions_file(link["connector_id"])
                if path.exists() and link["ledger_account"] and link["ledger_account"] in path.read_text():
                    db.execute(
                        "UPDATE account_links SET written_book_id=?, written_account=? WHERE connector_id=? AND external_id=?",
                        (context.book_id, link["ledger_account"], link["connector_id"], link["external_id"]),
                    )
                # A crash can land after an opening's provenance is committed and before the opening is written (#204).
                if jd.opening_id(link["connector_id"], link["external_id"]) not in ids:
                    db.execute(
                        "UPDATE account_state SET opening_undated=NULL WHERE connector_id=? AND external_id=?",
                        (link["connector_id"], link["external_id"]),
                    )
        return n

    @staticmethod
    def _settle_pending_sources(db, context: AppContext, connector_id: str | None, journal_ids: set) -> None:
        """A sync that died left its source rows pending: keep those whose exact entry reached the journal.

        An ID in the journal under any other entry may be that sync's row, edited since, so what an earlier
        import of the ID said no longer describes it and its source becomes unknown. An absent ID never landed.
        """
        for row in db.query("SELECT * FROM pending_import_sources WHERE book_id=?", (context.book_id,)):
            if connector_id and row["connector_id"] != connector_id:
                continue
            key = (context.book_id, row["connector_id"], row["ext_txn_id"])
            path = context.ledger.journal_dir / row["journal_file"]
            if path.exists() and row["entry"] in path.read_text(encoding="utf-8"):
                db.execute(
                    "INSERT OR REPLACE INTO import_sources(book_id,connector_id,ext_txn_id,posted,amount,currency,base_id) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (*key, row["posted"], row["amount"], row["currency"], row["base_id"]),
                )
            elif row["ext_txn_id"] in journal_ids:
                db.execute("DELETE FROM import_sources WHERE book_id=? AND connector_id=? AND ext_txn_id=?", key)
            db.execute("DELETE FROM pending_import_sources WHERE book_id=? AND connector_id=? AND ext_txn_id=?", key)

    def recover_ownership(self) -> None:
        """At startup recover idle connections, logging unavailable books without blocking healthy ones."""
        books = self.ctx.books.list() if self.ctx.books else [{"id": self.ctx.book_id}]
        for connection in self.db.query("SELECT id FROM connectors"):
            cid = connection["id"]
            try:
                with self.connection_lock(cid):
                    for book in books:
                        try:
                            self._recover_book(self.ctx.for_book(book["id"]), cid)
                        except (ApiError, LedgerError, OSError) as error:
                            log.error(
                                "Book %s recovery unavailable for connection %s: %s; restore or repair its registered journal and retry",
                                book["id"],
                                cid,
                                error,
                            )
                    self.db.execute(
                        "UPDATE sync_runs SET status='failed', error='Refresh interrupted; retry to recover journal writes', finished_at=? WHERE connector_id=? AND status IN ('running','queued')",
                        (_now(), cid),
                    )
                    self.db.execute(
                        "UPDATE book_sync_runs SET status='failed', error='Refresh interrupted; retry to recover journal writes' WHERE status='running' AND run_id IN (SELECT id FROM sync_runs WHERE connector_id=?)",
                        (cid,),
                    )
            except ApiError as e:
                if e.code != "conflict":
                    raise

    def rebuild_index(self) -> int:
        """Atomically rebuild import indexes from every book; retain non-rebuildable destination history."""
        with self._guard, ExitStack() as stack:
            for connection in self.db.query("SELECT id FROM connectors ORDER BY id"):
                stack.enter_context(self.connection_lock(connection["id"]))
            return self._rebuild_index()

    def _rebuild_index(self) -> int:
        books = self.ctx.books.list() if self.ctx.books else [{"id": self.ctx.book_id}]
        # Read every journal before removing any entries, so a missing/corrupt book preserves the index.
        contexts = [self.ctx.for_book(book["id"]) for book in books]
        for context in contexts:
            context.ledger.transactions("tag:ext_id")
        with self.db.lock:
            self.db.execute("SAVEPOINT rebuild")
            try:
                self.db.execute("DELETE FROM imported_txns")
                # Recovery uses transactions; savepoints allow nesting beneath this rebuild.
                result = sum(self._recover_book(context) for context in contexts)
                self.db.execute("RELEASE rebuild")
                return result
            except BaseException:
                self.db.execute("ROLLBACK TO rebuild")
                self.db.execute("RELEASE rebuild")
                raise

    @staticmethod
    def describe_run(run: dict) -> str:
        head = f"run {run['id']} [{run['connector_id']}] {run['status']}"
        if run.get("window_start"):
            head += f" window {run['window_start']}..{run['window_end']}"
        head += f" new={run['txns_new']} skipped={run['txns_skipped']} requests={run['requests_used']}"
        if run.get("error"):
            head += f"\n  error: {run['error']}"
        for warning in run.get("warnings") or []:
            head += f"\n  warning: {warning}"
        if note := _reauth_note(run):
            head += f"\n  {note}"
        for s in (run.get("accounts") or {}).get("accounts", []):
            head += f"\n  {s['ledger_account']}: +{s['new']} (skipped {s['skipped']}, pending {s['pending']}) reported {s['balance']} @ {s['balance_date']}"
            if s.get("valuations"):
                head += f"  valuations +{s['valuations']}"
            if s.get("possible_duplicates"):
                head += f"  {s['possible_duplicates']} possible duplicates, ledger {s.get('ledger_balance')}"
            if s.get("opening_undated"):
                head += "  opening balance not confirmed: no source date"
            if s.get("reconciled") is False and Decimal(s.get("delta") or 0):
                head += f"  MISMATCH ledger {s.get('ledger_balance')} delta {s.get('delta')}"
            elif s.get("balance_unverified"):
                head += f"  balance not checked: {'no balance reported' if s.get('balance_unreported') else 'no source date'}"
                if s.get("delta"):
                    head += f"  DIFFERENCE ledger {s.get('ledger_balance')} delta {s.get('delta')}"
                if check := s.get("dated_check"):
                    head += (
                        f"  MISMATCH on {check['date']}: ledger {check['ledger_balance']} "
                        f"source {check['balance']} delta {check['delta']}"
                    )
            elif s.get("balance_check_off"):
                head += "  balance checking off"
                if s.get("delta"):
                    head += f"  DIFFERENCE ledger {s.get('ledger_balance')} delta {s.get('delta')}"
        for u in (run.get("accounts") or {}).get("unmapped", []):
            head += f"\n  unmapped: {u['institution']} {u['name']} [{u['id']}] balance {u['balance']}"
        return head


def _run_dict(row: dict) -> dict:
    d = dict(row)
    kind = d.pop("connector_kind", None)
    d["dry_run"] = bool(d.get("dry_run"))
    d["accounts"] = json.loads(d.pop("accounts_json") or "null")
    d["warnings"] = json.loads(d.get("warnings") or "[]")
    d["warning_groups"] = json.loads(d.get("warning_groups") or "[]")
    if d["status"] == "done" and d.get("error"):
        # Rows written before the warnings column existed kept a done run's caveats in `error`.
        d["warnings"] = _dedupe(d["warnings"] + [d["error"]])
        d["error"] = None
    d["legacy_warnings"] = list(d["warnings"])
    # A lapsed bank login surfaces as an "auth required" caveat (SimpleFIN keeps returning 200 with the other
    # accounts) or, if nothing came back at all, as the failure itself. Either way only a person can fix it,
    # so the run says so and, when the connector kind has one, where.
    d["needs_reauth"] = any(needs_reauth(m) for m in [d.get("error"), *d["warnings"]])
    d["reauth"] = reauth_target(kind) if d["needs_reauth"] else None
    return d


def _reauth_note(run: dict) -> str | None:
    """The agent-facing line that says a person has to redo the institution login (and where, if known)."""
    if not run.get("needs_reauth"):
        return None
    target = run.get("reauth")
    if target:
        return f"ACTION NEEDED: re-authenticate in {target['service']} at {target['url']}"
    return "ACTION NEEDED: the institution login must be re-authenticated by a person"


def _dedupe(items: list[str]) -> list[str]:
    """Distinct warnings in first-seen order: a connector re-emits the same caveat for every affected entity."""
    return list(dict.fromkeys(w for w in items if w))
