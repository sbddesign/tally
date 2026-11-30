"""Statement acceptance and processing facts, separate from journal accounting truth.

The caller holds manual_files_lock while accepting, finishing file moves, or claiming a
run's inputs. A run claims before fetch; an upload accepted afterward belongs to a later run.
No shared run totals are represented as per-file transaction counts.
"""

from __future__ import annotations

import hashlib
import os

from ..errors import ApiError


def _now():
    from .service import _now as now

    return now()


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _finish_files(sync, row):
    from .service import MANUAL_ID, STAGING_DIR

    service = sync.for_book(sync.ctx.for_book(row["book_id"]))
    service._manual_account(row["external_id"])
    root = service.inbox_dir(MANUAL_ID)
    live = root / row["external_id"]
    staged = root / STAGING_DIR / row["external_id"]
    moves = []
    for name, digest in ((row["file_name"] + ".rules", row["rules_sha256"]), (row["file_name"], row["file_sha256"])):
        target = live / name
        source = target if target.is_file() else staged / name
        if not source.is_file() or _digest(source) != digest:
            raise ApiError(
                "conflict",
                "The accepted source file or rules are missing or changed. Restore them or upload a new statement.",
                409,
            )
        if source != target:
            moves.append((source, target))
    for source, target in moves:
        os.replace(source, target)
    sync.db.execute(
        "UPDATE statement_imports SET files_ready=1, status='pending', message=NULL, updated_at=? WHERE id=?",
        (_now(), row["id"]),
    )


def accept(sync, slug, name):
    from .service import INBOX_NAME

    sync._manual_account(slug)
    if not INBOX_NAME.fullmatch(name) or not name.endswith(".csv"):
        raise ApiError("validation", "Use the file token returned by the statement preview.", 422)
    row = sync.db.one(
        "SELECT * FROM statement_imports WHERE book_id=? AND external_id=? AND file_name=?",
        (sync.ctx.book_id, slug, name),
    )
    if row is None:
        csv = sync.staged_file(slug, name)
        rules = csv.with_name(csv.name + ".rules")
        if not rules.is_file():
            raise ApiError("conflict", "preview the file before importing it", 409)
        now = _now()
        sync.db.execute(
            "INSERT INTO statement_imports(book_id,external_id,file_name,file_sha256,rules_sha256,submitted_at,updated_at) VALUES(?,?,?,?,?,?,?)",
            (sync.ctx.book_id, slug, name, _digest(csv), _digest(rules), now, now),
        )
        row = sync.db.one(
            "SELECT * FROM statement_imports WHERE book_id=? AND external_id=? AND file_name=?",
            (sync.ctx.book_id, slug, name),
        )
    if not row["files_ready"] and row["status"] != "source_changed":
        try:
            _finish_files(sync, row)
        except (OSError, ApiError) as e:
            sync.db.execute(
                "UPDATE statement_imports SET status='failed', message=?, updated_at=? WHERE id=?",
                ("Could not finish saving the accepted files. Retry the import from its account.", _now(), row["id"]),
            )
            if isinstance(e, ApiError):
                raise
            raise ApiError(
                "conflict",
                "Could not finish saving this statement. Its import is recorded; retry from the account.",
                409,
            ) from e
    return sync.db.one("SELECT * FROM statement_imports WHERE id=?", (row["id"],))


def recover_files(sync):
    """Finish interrupted moves before taking the refresh's private input copy."""
    for row in sync.db.query(
        "SELECT * FROM statement_imports WHERE files_ready=0 AND status!='source_changed' ORDER BY id"
    ):
        try:
            _finish_files(sync, row)
        except (OSError, ApiError):
            sync.db.execute(
                "UPDATE statement_imports SET status='failed', message=?, updated_at=? WHERE id=?",
                (
                    "Source files are missing, changed, or could not be saved. Restore them or upload a new statement.",
                    _now(),
                    row["id"],
                ),
            )


def claim(sync, run_id, source_root):
    """Attribute only the exact accepted bytes in this run's private input copy."""
    from .service import MANUAL_ID

    rows = sync.db.query(
        "SELECT * FROM statement_imports WHERE status IN ('pending','failed','processing') ORDER BY id"
    )
    for row in rows:
        folder = source_root / row["external_id"]
        if not row["files_ready"] and not (folder / row["file_name"]).exists():
            continue  # an interrupted move has not exposed the CSV to this fetch
        try:
            matches = all(
                _digest(folder / name) == digest
                for name, digest in (
                    (row["file_name"], row["file_sha256"]),
                    (row["file_name"] + ".rules", row["rules_sha256"]),
                )
            )
        except OSError:
            matches = False
        if not matches:
            sync.db.execute(
                "UPDATE statement_imports SET status='source_changed', message=?, updated_at=? WHERE id=?",
                (
                    "The accepted source or rules changed or went missing before completion. "
                    "Refreshes read the current files, so this upload's result cannot be verified. "
                    "Upload and preview the revised statement to track it as a new import.",
                    _now(),
                    row["id"],
                ),
            )
            continue
        link = sync.db.one(
            "SELECT 1 FROM account_links WHERE connector_id=? AND external_id=? AND book_id=? AND status='mapped'",
            (MANUAL_ID, row["external_id"], row["book_id"]),
        )
        if link:
            sync.db.execute(
                "UPDATE statement_imports SET status='processing', run_id=?, message=NULL, updated_at=? WHERE id=?",
                (run_id, _now(), row["id"]),
            )


def finish(sync, run_id, covered_accounts, outcome):
    run = sync.db.one("SELECT warnings FROM sync_runs WHERE id=?", (run_id,))
    for row in sync.db.query("SELECT * FROM statement_imports WHERE run_id=? AND status='processing'", (run_id,)):
        book = sync.db.one("SELECT status FROM book_sync_runs WHERE run_id=? AND book_id=?", (run_id, row["book_id"]))
        if book and book["status"] == "done" and row["external_id"] in covered_accounts:
            warnings = bool(run["warnings"]) or outcome != "done"
            status = "completed_with_warnings" if warnings else "completed"
            message = "The shared refresh reported warnings. Review its results." if warnings else None
        elif book and book["status"] == "done":
            # Filedrop successfully parsed every file but omitted an account with no transactions
            # or balances. Do not seed a zero opening balance or keep asking to retry a valid empty file.
            status = "completed_empty"
            message = "The statement was read successfully. That refresh found no transactions or balances to import for this account."
        else:
            status = "failed"
            message = "The shared refresh did not complete this account import. Review its results and retry."
        sync.db.execute(
            "UPDATE statement_imports SET status=?, message=?, updated_at=? WHERE id=?",
            (status, message, _now(), row["id"]),
        )


def recover_interrupted(sync):
    """Only the holder of the manual-feed process lock may declare a worker interrupted."""
    from .service import MANUAL_ID

    try:
        with sync.connection_lock(MANUAL_ID):
            sync.db.execute(
                "UPDATE sync_runs SET status='failed', error=?, finished_at=? WHERE connector_id=? AND status IN ('queued','running') AND id IN (SELECT run_id FROM statement_imports WHERE status='processing')",
                ("The previous refresh was interrupted.", _now(), MANUAL_ID),
            )
            sync.db.execute(
                "UPDATE statement_imports SET status='failed', message=?, updated_at=? WHERE status='processing'",
                ("The previous refresh was interrupted. Retry this import.", _now()),
            )
    except ApiError as e:
        if e.status != 409:
            raise


def history(sync, slug):
    from .service import MANUAL_ID

    sync._manual_account(slug)
    rows = sync.db.query(
        "SELECT id,file_name,status,submitted_at,updated_at,run_id,message FROM statement_imports WHERE book_id=? AND external_id=? ORDER BY id DESC",
        (sync.ctx.book_id, slug),
    )
    folder = sync.inbox_dir(MANUAL_ID) / slug
    known = {row["file_name"] for row in rows}
    for row in rows:
        row["source_available"] = (folder / row["file_name"]).is_file()
    for file in sorted(folder.glob("*.csv")):
        if file.name != "balances.csv" and file.name not in known:
            rows.append(
                {
                    "id": None,
                    "file_name": file.name,
                    "status": "retained",
                    "submitted_at": None,
                    "updated_at": None,
                    "run_id": None,
                    "message": "This source has no tracked upload event. Its original processing details are unavailable.",
                    "source_available": True,
                }
            )
    return rows
