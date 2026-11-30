"""Rename a book account and its descendants without changing feed or transaction identities."""

import re
from contextlib import ExitStack

from tally_core.account_rename import rename_in_batch, renamed

from .errors import ApiError

RESERVED = {"equity:opening-balances", "equity:unclassified"}
PATH = re.compile(r"[a-z][a-z0-9_-]*(?::[a-z0-9][a-z0-9 _-]*)+")


def rename_account(service, old: str, new: str) -> dict:
    c = service.ctx
    if not PATH.fullmatch(new) or any(p != p.strip() or "  " in p for p in new.split(":")):
        raise ApiError(
            "validation",
            "Use a full account path with lowercase letters, numbers, spaces or hyphens, separated by colons.",
            422,
        )
    if ":" not in old or old in RESERVED or new in RESERVED:
        raise ApiError("validation", "This built-in account cannot be renamed or used as the destination.", 422)
    if old.split(":")[0] != new.split(":")[0]:
        raise ApiError("validation", "Keep the same account type (the first part of the path).", 422)
    if old == new or new.startswith(old + ":") or old.startswith(new + ":"):
        raise ApiError("validation", "Choose a different path outside this account's own hierarchy.", 422)

    # Match the sync service's guard -> connector locks -> writer -> database lock order.
    with service._guard, ExitStack() as locks:
        if service._active:
            raise ApiError("conflict", "Wait for the running feed refresh to finish, then rename the account.", 409)
        for row in service.db.query("SELECT id FROM connectors ORDER BY id"):
            locks.enter_context(service.connection_lock(row["id"]))
        with c.writer.batch(f"tally: rename {old} to {new}") as batch:
            # Destination history and links may reserve an account even if its declaration was removed.
            for table, book_col, path_col in (
                ("account_links", "book_id", "ledger_account"),
                ("account_links", "written_book_id", "written_account"),
                ("account_links", "book_id", "valuation_account"),
                ("account_destinations", "book_id", "ledger_account"),
            ):
                for row in service.db.query(f"SELECT {path_col} AS path FROM {table} WHERE {book_col}=?", (c.book_id,)):
                    path = row["path"]
                    if path and (path == new or path.startswith(new + ":")):
                        raise ApiError(
                            "conflict", "That account path is already reserved by a feed; choose another.", 409
                        )
            affected = rename_in_batch(batch, old, new)
            with service.db.transaction() as db:
                for row in db.query(
                    "SELECT * FROM account_links WHERE book_id=? OR written_book_id=?", (c.book_id, c.book_id)
                ):
                    changes = {}
                    if row["book_id"] == c.book_id:
                        for key in ("ledger_account", "valuation_account"):
                            changes[key] = renamed(row[key], old, new)
                    if row["written_book_id"] == c.book_id:
                        changes["written_account"] = renamed(row["written_account"], old, new)
                    db.execute(
                        "UPDATE account_links SET "
                        + ", ".join(f"{key}=?" for key in changes)
                        + " WHERE connector_id=? AND external_id=?",
                        (*changes.values(), row["connector_id"], row["external_id"]),
                    )
                    # Manual folder IDs and user-chosen display names are independent of
                    # ledger paths. Keep account.json and staged snapshots unchanged.
                for row in db.query("SELECT * FROM account_destinations WHERE book_id=?", (c.book_id,)):
                    db.execute(
                        "UPDATE account_destinations SET ledger_account=? WHERE connector_id=? AND external_id=?",
                        (renamed(row["ledger_account"], old, new), row["connector_id"], row["external_id"]),
                    )
                for row in db.query("SELECT * FROM deleted_imports WHERE book_id=?", (c.book_id,)):
                    db.execute(
                        "UPDATE deleted_imports SET ledger_account=? WHERE book_id=? AND connector_id=? AND ext_txn_id=?",
                        (renamed(row["ledger_account"], old, new), c.book_id, row["connector_id"], row["ext_txn_id"]),
                    )
                c.ledger.check()
        return {"old_account": old, "ledger_account": new, "renamed_accounts": affected, "git_sha": batch.result.commit}
