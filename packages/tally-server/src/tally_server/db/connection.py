"""A tiny sqlite3 wrapper: one connection, a lock, dict rows, schema on open."""

from __future__ import annotations

import os
import sqlite3
import threading
import uuid
from pathlib import Path

SCHEMA = Path(__file__).with_name("schema.sql")

# Columns added after the first release: (table, column, definition). schema.sql already has them for new
# databases; existing ones get an ALTER TABLE on open. Keep this list append-only.
MIGRATIONS: list[tuple[str, str, str]] = [
    ("account_links", "valuation_account", "TEXT"),
    ("sync_runs", "warnings", "TEXT"),
    ("bitcoin_setup_jobs", "form_json", "TEXT"),
    ("agent_connections", "book_scope_json", "TEXT"),
    ("sync_runs", "warning_groups", "TEXT"),
    ("account_state", "max_balance_date", "TEXT"),
    ("account_state", "last_balance_date_reported", "INTEGER"),
    ("account_state", "dated_balance", "TEXT"),
    ("account_state", "dated_balance_date", "TEXT"),
    ("bitcoin_setup_jobs", "import_seconds", "INTEGER"),
    ("account_state", "opening_undated", "TEXT"),
    ("import_sources", "base_id", "TEXT"),
    ("pending_import_sources", "base_id", "TEXT"),
    ("deleted_imports", "base_id", "TEXT"),
    ("account_state", "balance_unreported", "INTEGER NOT NULL DEFAULT 0"),
    ("account_state", "opening_held", "INTEGER NOT NULL DEFAULT 0"),
    ("account_state", "opening_stuck", "TEXT"),
]


class Database:
    def __init__(self, path: str = ":memory:"):
        self.path = path
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.lock = threading.RLock()
        with self.lock:
            if path != ":memory:":
                self.conn.execute("PRAGMA journal_mode=WAL")
            self.conn.execute("PRAGMA foreign_keys=ON")
            # Back up before any legacy schema mutation. SQLite backup includes WAL data.
            version = self.conn.execute("PRAGMA user_version").fetchone()[0]
            legacy = self.conn.execute("SELECT 1 FROM sqlite_master WHERE name='account_links'").fetchone()
            if version < 1 and legacy and path != ":memory:":
                backup_path = Path(path + ".pre-books.bak")
                if not backup_path.exists():
                    temporary = backup_path.with_suffix(".tmp")
                    with sqlite3.connect(str(temporary)) as backup:
                        self.conn.backup(backup)
                    os.replace(temporary, backup_path)
            self.conn.executescript(SCHEMA.read_text(encoding="utf-8"))
            self._migrate()

    def _migrate(self) -> None:
        added_max_balance_date = added_dated_balance = False
        for table, column, definition in MIGRATIONS:
            have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})").fetchall()}
            if column not in have:
                self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                if table == "account_state" and column == "max_balance_date":
                    added_max_balance_date = True
                if table == "account_state" and column == "dated_balance_date":
                    added_dated_balance = True
        if added_max_balance_date:
            # Older SimpleFIN snapshots did not record whether their date came from the source or the
            # refresh-date fallback. Start their high-water mark with the next source-dated refresh.
            self.conn.execute(
                "UPDATE account_state SET max_balance_date=last_balance_date "
                "WHERE max_balance_date IS NULL AND last_balance_date IS NOT NULL "
                "AND NOT EXISTS (SELECT 1 FROM connectors WHERE connectors.id=account_state.connector_id "
                "AND connectors.kind='simplefin')"
            )

        if added_dated_balance:
            # The next undated refresh replaces last_balance, so keep what the source dated before this column existed.
            self.conn.execute(
                "UPDATE account_state SET dated_balance=last_balance, dated_balance_date=last_balance_date "
                "WHERE last_balance_date_reported=1"
            )

        if self.conn.execute("PRAGMA user_version").fetchone()[0] < 1:
            with self.transaction():
                for table, column, definition in [
                    ("account_links", "book_id", "TEXT"),
                    ("account_links", "written_book_id", "TEXT"),
                    ("account_links", "written_account", "TEXT"),
                    ("imported_txns", "book_id", "TEXT NOT NULL DEFAULT 'default'"),
                ]:
                    have = {r[1] for r in self.conn.execute(f"PRAGMA table_info({table})")}
                    if column not in have:
                        self.conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
                self.conn.execute("UPDATE account_links SET book_id='default' WHERE ledger_account IS NOT NULL")
                self.conn.execute(
                    "CREATE TABLE IF NOT EXISTS book_sync_runs (run_id INTEGER NOT NULL, book_id TEXT NOT NULL, status TEXT NOT NULL, txns_new INTEGER NOT NULL DEFAULT 0, txns_skipped INTEGER NOT NULL DEFAULT 0, error TEXT, git_sha TEXT, PRIMARY KEY(run_id,book_id))"
                )
                self.conn.execute(
                    "INSERT OR IGNORE INTO book_sync_runs SELECT id, 'default', status, txns_new, txns_skipped, error, git_sha FROM sync_runs"
                )
                self.conn.execute("ALTER TABLE imported_txns RENAME TO imported_txns_legacy")
                self.conn.execute(
                    "CREATE TABLE imported_txns (connector_id TEXT NOT NULL, ext_txn_id TEXT NOT NULL, journal_file TEXT NOT NULL, run_id INTEGER, imported_at TEXT NOT NULL, book_id TEXT NOT NULL DEFAULT 'default', PRIMARY KEY(book_id, connector_id, ext_txn_id))"
                )
                self.conn.execute(
                    "INSERT INTO imported_txns SELECT connector_id, ext_txn_id, journal_file, run_id, imported_at, book_id FROM imported_txns_legacy"
                )
                self.conn.execute("DROP TABLE imported_txns_legacy")
                self.conn.execute("PRAGMA user_version=1")

    def execute(self, sql: str, params: tuple | dict = ()) -> sqlite3.Cursor:
        with self.lock:
            return self.conn.execute(sql, params)

    def query(self, sql: str, params: tuple | dict = ()) -> list[dict]:
        with self.lock:
            return [dict(r) for r in self.conn.execute(sql, params).fetchall()]

    def one(self, sql: str, params: tuple | dict = ()) -> dict | None:
        rows = self.query(sql, params)
        return rows[0] if rows else None

    def transaction(self):
        return _Txn(self)

    def close(self) -> None:
        with self.lock:
            self.conn.close()


class _Txn:
    def __init__(self, db: Database):
        self.db = db

    def __enter__(self):
        self.db.lock.acquire()
        self.savepoint = "txn_" + uuid.uuid4().hex
        self.db.conn.execute(f"SAVEPOINT {self.savepoint}")
        return self.db

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.db.conn.execute(f"RELEASE {self.savepoint}")
            else:
                self.db.conn.execute(f"ROLLBACK TO {self.savepoint}")
                self.db.conn.execute(f"RELEASE {self.savepoint}")
        finally:
            self.db.lock.release()
        return False
