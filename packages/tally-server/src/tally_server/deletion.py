"""Book-scoped deletions coordinated with feed locks, journal validation and sync metadata."""

import datetime as dt
import re
import shutil
import uuid
from contextlib import ExitStack, contextmanager
from decimal import Decimal

from tally_core.deletion import delete_account_in_batch, delete_transaction_in_batch
from tally_core.editing import raw_transactions, snapshot, source
from tally_core.models import LedgerError
from tally_core.writer import Replace

from .account_rename import RESERVED
from .errors import ApiError
from .sync import journal_delta as jd
from .sync import warnings as feed_warnings
from .sync.service import INBOX_NAME, MANUAL_ID, STAGING_DIR, _now


@contextmanager
def idle_feeds(service):
    # Same order as assignment/rename: guard -> connection locks -> writer -> DB.
    with service._guard, ExitStack() as locks:
        if service._active:
            raise ApiError("conflict", "Wait for the running feed refresh to finish before deleting.", 409)
        for row in service.db.query("SELECT id FROM connectors ORDER BY id"):
            locks.enter_context(service.connection_lock(row["id"]))
        yield


def _remember_deleted_row(db, book_id, eid, target, tags, links):
    """Inbox files are re-read on every sync, so without a record the next one writes this row again (#174)."""
    connector_id = tags.get("connector") or eid.split(":", 1)[0]
    feed = db.one("SELECT kind FROM connectors WHERE id=?", (connector_id,))
    if not feed or feed["kind"] != "filedrop" or ":opening:" in eid or ":valuation:" in eid:
        return
    account = next(
        (
            link["ledger_account"]
            for link in links
            if link["connector_id"] == connector_id and eid.startswith(f"{connector_id}:{link['external_id']}:")
        ),
        None,
    )
    key = (book_id, connector_id, eid)
    # A sync died around this row and recovery has not settled it: what the file said is not known.
    unsettled = db.one("SELECT 1 FROM pending_import_sources WHERE book_id=? AND connector_id=? AND ext_txn_id=?", key)
    source = (
        None
        if unsettled
        else db.one(
            "SELECT posted,amount,currency,base_id FROM import_sources WHERE book_id=? AND connector_id=? AND ext_txn_id=?",
            key,
        )
    )
    db.execute("DELETE FROM pending_import_sources WHERE book_id=? AND connector_id=? AND ext_txn_id=?", key)
    if source:
        date, amount, currency = source["posted"], source["amount"], source["currency"]
    else:
        # Imported before sources were kept. The entry may have been edited, so it can only find re-minted rows.
        date, amount, currency = target["tdate"], None, None
        amounts = [a for p in target["tpostings"] if p["paccount"] == account for a in p["pamount"]]
        if len(amounts) == 1:
            quantity = amounts[0]["aquantity"]
            amount = str(Decimal(quantity["decimalMantissa"]).scaleb(-quantity["decimalPlaces"]))
            currency = "USD" if amounts[0]["acommodity"] == "$" else amounts[0]["acommodity"]
    # This ID may have held a position in a repeated code before it held this row, and the code still repeats (#226).
    earlier = db.one("SELECT base_id FROM deleted_imports WHERE book_id=? AND connector_id=? AND ext_txn_id=?", key)
    repeated_code = (
        earlier["base_id"]
        if earlier and earlier["base_id"] and jd.ext_id(connector_id, earlier["base_id"]) != eid
        else None
    )
    db.execute(
        "INSERT OR REPLACE INTO deleted_imports(book_id,connector_id,ext_txn_id,ledger_account,posted,amount,currency,"
        "deleted_at,source_known,base_id) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            book_id,
            connector_id,
            eid,
            account,
            date,
            amount,
            currency,
            _now(),
            int(bool(source)),
            repeated_code or (source["base_id"] if source else None),
        ),
    )


def delete_transaction(service, transaction_id, expected_revision):
    c = service.ctx
    with idle_feeds(service), c.writer.batch(f"tally: delete transaction {transaction_id}") as batch:
        files, _ = snapshot(c.ledger)
        before = raw_transactions(c.ledger)
        target = delete_transaction_in_batch(batch, transaction_id, expected_revision)
        accounts = {p["paccount"] for p in target["tpostings"]}
        links = service.db.query("SELECT * FROM account_links WHERE book_id=? AND status='mapped'", (c.book_id,))
        connectors = {link["connector_id"] for link in links if link["ledger_account"] in accounts}
        reconciliation = []
        with service.db.transaction() as db:
            for cid in sorted(connectors):
                path = jd.assertions_file(cid)
                if (c.ledger.journal_dir / path).exists() and path not in files:
                    raise LedgerError("assertion file is not a regular included file in this book")
                if any(
                    line
                    and not line[0].isspace()
                    and not line.startswith((";", "#"))
                    and not re.match(r"^\d{4}-\d{2}-\d{2} ", line)
                    for line in files.get(path, "").splitlines()
                ):
                    raise LedgerError("assertion file contains journal directives; no changes were saved")
                for t in before:
                    name, _, _, _ = source(c.ledger, files, t)
                    if name == path and (
                        dict(t.get("ttags", [])).get("connector") != cid
                        or any(
                            not p.get("pbalanceassertion")
                            or any(Decimal(str(a["aquantity"]["decimalMantissa"])) != 0 for a in p["pamount"])
                            for p in t["tpostings"]
                        )
                    ):
                        raise LedgerError("assertion file contains ordinary activity; no changes were saved")
                assertions = []
                for link in (link for link in links if link["connector_id"] == cid):
                    state = (
                        db.one(
                            "SELECT * FROM account_state WHERE connector_id=? AND external_id=?",
                            (cid, link["external_id"]),
                        )
                        or {}
                    )
                    check = jd.dated_check(state)
                    if not link["assert_balance"] or check is None:
                        continue
                    date, balance = check
                    currency = service._staged_currency(cid, link["external_id"])
                    delta = jd.round_balance(Decimal(balance), currency) - jd.ledger_balance(
                        c.ledger, link["ledger_account"], currency, as_of=dt.date.fromisoformat(date)
                    )
                    if delta == 0:
                        assertions.append(
                            dict(
                                ledger_account=link["ledger_account"],
                                name=link["ledger_account"],
                                date=date,
                                balance=balance,
                                currency=currency,
                            )
                        )
                    # A balance that agrees says nothing about a source change still waiting for review (#212).
                    changed = feed_warnings.has_unreviewed(db, cid, jd.SOURCE_CHANGED_CODE, link["external_id"])
                    db.execute(
                        "UPDATE account_state SET needs_reconciliation=?, delta=?, last_asserted_date=?, "
                        "last_asserted_balance=? WHERE connector_id=? AND external_id=?",
                        (
                            int(delta != 0 or changed),
                            str(delta) if delta else None,
                            date if not delta else None,
                            balance if not delta else None,
                            cid,
                            link["external_id"],
                        ),
                    )
                    if delta:
                        reconciliation.append(
                            dict(
                                account=link["ledger_account"],
                                delta=str(delta),
                                currency=currency,
                                needs_reconciliation=True,
                            )
                        )
                path = jd.assertions_file(cid)
                if assertions or (c.ledger.journal_dir / path).exists():
                    batch.apply([Replace(path, jd.render_assertions(cid, assertions, None))], check_assertions=False)
            # User-authored assertions and every other book invariant still apply.
            batch.check()
            tags = dict(target.get("ttags", []))
            eid = tags.get("ext_id")
            # A duplicate with this same identity may remain: do not release its dedupe protection.
            if eid and not any(t.tags.get("ext_id") == eid for t in c.ledger.transactions("tag:ext_id")):
                db.execute("DELETE FROM imported_txns WHERE book_id=? AND ext_txn_id=?", (c.book_id, eid))
                _remember_deleted_row(db, c.book_id, eid, target, tags, links)
    return {
        "deleted_transaction_id": transaction_id,
        "git_sha": batch.result.commit,
        "reconciliation": reconciliation,
        "notice": "Inspect again before the next deletion. Rows from uploaded files stay deleted while their file holds them unchanged; a row imported before sources were recorded stays deleted even if its file changes, and returns only through import_transaction with its exact ext_id. Correct the source before refreshing other feeds; they can re-import a deleted source ID.",
    }


def delete_account(service, account, confirm_account):
    if not account or confirm_account != account:
        raise ApiError("validation", "Confirm deletion by repeating the exact account path.", 422)
    if ":" not in account or account in RESERVED:
        raise ApiError("validation", "Built-in account groups and bookkeeping accounts cannot be deleted.", 422)
    c = service.ctx
    moved = []
    with idle_feeds(service), service.manual_files_lock():
        try:
            with c.writer.batch(f"tally: delete unused account {account}") as batch:
                delete_account_in_batch(batch, account)
                links = service.db.query(
                    "SELECT * FROM account_links WHERE (book_id=? AND ledger_account=?) "
                    "OR (written_book_id=? AND written_account=?)",
                    (c.book_id, account, c.book_id, account),
                )
                # A written destination is deliberately permanent. Only erase it when this book's
                # history is empty for the account (verified above), never another book's reservation.
                if any(
                    link["book_id"] not in (None, c.book_id) or link["written_book_id"] not in (None, c.book_id)
                    for link in links
                ):
                    raise ApiError("conflict", "A feed mapping belongs to another book; no changes were saved.", 409)
                for link in links:
                    if link["connector_id"] != MANUAL_ID:
                        continue
                    slug = link["external_id"]
                    if not INBOX_NAME.fullmatch(slug):
                        raise ApiError("conflict", "Invalid manual account folder; no changes were saved.", 409)
                    root = service.inbox_dir(MANUAL_ID).resolve()
                    for path in (root / slug, root / STAGING_DIR / slug):
                        if path.is_symlink() or not path.resolve().is_relative_to(root):
                            raise ApiError("conflict", "Manual account folder is outside its inbox.", 409)
                        if path.exists():
                            backup = root / (".deleting-" + uuid.uuid4().hex)
                            path.rename(backup)
                            moved.append((path, backup))
                with service.db.transaction() as db:
                    for link in links:
                        key = (link["connector_id"], link["external_id"])
                        if link["connector_id"] == MANUAL_ID:
                            db.execute(
                                "DELETE FROM statement_imports WHERE book_id=? AND external_id=?",
                                (c.book_id, link["external_id"]),
                            )
                            # The folder is gone and the name can be reused, so these IDs mean nothing now.
                            prefix = f"{MANUAL_ID}:{link['external_id']}:"
                            for table in ("deleted_imports", "import_sources"):
                                db.execute(
                                    f"DELETE FROM {table} WHERE book_id=? AND substr(ext_txn_id,1,?)=?",
                                    (c.book_id, len(prefix), prefix),
                                )
                            for table in ("account_links", "account_state", "staged_accounts", "staged_txns"):
                                db.execute(f"DELETE FROM {table} WHERE connector_id=? AND external_id=?", key)
                        else:
                            db.execute(
                                "UPDATE account_links SET book_id=NULL, ledger_account=NULL, status='unmapped', "
                                "written_book_id=NULL, written_account=NULL, valuation_account=NULL "
                                "WHERE connector_id=? AND external_id=?",
                                key,
                            )
                            db.execute("DELETE FROM account_state WHERE connector_id=? AND external_id=?", key)
                    db.execute(
                        "DELETE FROM account_destinations WHERE book_id=? AND ledger_account=?", (c.book_id, account)
                    )
                    db.execute(
                        "UPDATE account_links SET valuation_account=NULL WHERE book_id=? AND valuation_account=?",
                        (c.book_id, account),
                    )
                    c.ledger.check()
        except Exception:
            for path, backup in reversed(moved):
                backup.rename(path)
            raise
        warnings = []
        for _, backup in moved:
            try:
                shutil.rmtree(backup)
            except OSError:
                warnings.append("Account deleted; an inactive inbox backup could not be removed.")
    return {"deleted_account": account, "git_sha": batch.result.commit, "warnings": warnings}
