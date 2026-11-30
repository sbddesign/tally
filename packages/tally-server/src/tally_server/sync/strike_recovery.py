"""Recover API-identified dateless deposits and reconcile their opening plug atomically."""

from __future__ import annotations

import datetime as dt
import json
import logging
import re
from collections import Counter, defaultdict
from decimal import Decimal, localcontext

from tally_connectors.strike.connector import deposit_txns
from tally_core import editing
from tally_core.models import LedgerError
from tally_core.writer import Append, Replace, format_transaction

from ..errors import ApiError
from . import journal_delta as jd


def recover(service, connector_id: str, external_account_id: str, items: list[dict], expected_revision: str):
    if not isinstance(items, list) or not 1 <= len(items) <= 200:
        raise ValueError("Supply 1–200 deposit IDs and documented settlement dates.")
    dates = {}
    prefix = f"{connector_id}:deposit:"
    for item in items:
        if not isinstance(item, dict) or set(item) != {"ext_id", "settlement_date"}:
            raise ValueError("Each item requires exactly ext_id and settlement_date.")
        eid = item["ext_id"]
        if not isinstance(eid, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,255}", eid):
            raise ValueError("Copy the exact native deposit ext_id; do not normalize it.")
        if not eid.startswith(prefix) or not eid[len(prefix) :] or ":" in eid[len(prefix) :]:
            raise ValueError("Only native deposit IDs from this Strike connection are supported.")
        date = item["settlement_date"]
        if not isinstance(date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
            raise ValueError("settlement_date must be a documented YYYY-MM-DD date, never an estimate.")
        if eid in dates:
            raise ValueError("Duplicate deposit ID in request.")
        dates[eid] = dt.date.fromisoformat(date)

    context = service.ctx
    ledger = context.ledger
    with service.connection_lock(connector_id):
        connector = service.db.one("SELECT kind FROM connectors WHERE id=?", (connector_id,))
        link = service.db.one(
            "SELECT * FROM account_links WHERE connector_id=? AND external_id=?", (connector_id, external_account_id)
        )
        if (
            not connector
            or connector["kind"] != "strike"
            or not link
            or link["status"] != "mapped"
            or link["book_id"] != context.book_id
            or (service.allowed_book_ids is not None and context.book_id not in service.allowed_book_ids)
        ):
            raise ApiError("not_found", "No mapped Strike account in this book.", 404)
        if not link["assert_balance"] or link["valuation_account"]:
            raise ValueError("Recovery requires an asserted Strike account without market-value adjustments.")
        staged = service.db.one(
            "SELECT snapshot_json FROM staged_accounts WHERE connector_id=? AND external_id=?",
            (connector_id, external_account_id),
        )
        if not staged:
            raise ValueError("Refresh the account before recovering deposits.")
        account = json.loads(staged["snapshot_json"])
        if account.get("balance") is None:
            raise ValueError("Strike reported no balance for this account; refresh it once it does.")
        currency, balance_date = account["currency"], dt.date.fromisoformat(account["balance_date"])
        if any(date > balance_date or date == dt.date.min for date in dates.values()):
            raise ValueError("Settlement dates must be on or before the saved statement date and after 0001-01-01.")
        if link["history_start"] and any(
            date < dt.date.fromisoformat(link["history_start"]) for date in dates.values()
        ):
            raise ValueError("A settlement date precedes the account's configured history start.")
        with context.writer.lock():
            if editing.snapshot(ledger)[1] != expected_revision:
                raise LedgerError("book changed; inspect_transactions again before recovery")
        # Native IDs and amounts come from the authenticated API. The caller supplies only missing dates.
        deposits = {str(d["id"]): d for d in service.connector(connector_id).client.deposits()}
        recovered = {}
        for eid, date in dates.items():
            native_id = eid[len(prefix) :]
            record = deposits.get(native_id)
            if not record or record.get("state") != "COMPLETED":
                raise ValueError(f"{eid}: no completed native deposit; cannot match or invent history.")
            if record.get("completed") or record.get("created"):
                raise ValueError(f"{eid}: the API already supplies a date; use the normal sync path.")
            warnings = []
            rows = deposit_txns(record, {native_id: date}, warnings, date)
            if len(rows) != 1 or rows[0][0] != currency or warnings or rows[0][1].pending:
                raise ValueError(f"{eid}: deposit does not match the linked currency or supported settlement shape.")
            recovered[eid] = rows[0][1]

        with context.writer.batch(f"tally: recover {len(items)} Strike deposits and reconcile opening") as batch:
            files, revision = editing.snapshot(ledger)
            if revision != expected_revision:
                raise LedgerError("book changed; inspect_transactions again before recovery")
            before = editing.raw_transactions(ledger)
            quantities = defaultdict(list)
            for row in ledger._csv("print", "--round=none"):
                quantities[int(row["txnidx"])].append(row)
            applied, skipped = {}, []
            for eid, transaction in recovered.items():
                matches = [t for t in before if any(k == "ext_id" and v == eid for k, v in t.get("ttags", []))]
                if matches:
                    target = editing.select_transaction(before, ext_id=eid)
                    postings = editing.structured_postings(target, quantities[target["tindex"]])
                    wallet = [p for p in postings if p["account"] == link["ledger_account"]]
                    unit = "$" if currency == "USD" else currency
                    if (
                        target["tdate"] != transaction.posted.isoformat()
                        or len(wallet) != 1
                        or wallet[0]["type"] != "RegularPosting"
                        or len(wallet[0]["amounts"]) != 1
                        or wallet[0]["amounts"][0]["currency"] != unit
                        or Decimal(wallet[0]["amounts"][0]["amount"]) != transaction.amount
                    ):
                        raise ValueError(f"{eid}: existing journal entry differs; operator reconciliation is required.")
                    skipped.append(eid)
                else:
                    applied[eid] = transaction
            if applied:
                opening_id = jd.opening_id(connector_id, external_account_id)
                if not any(k == "ext_id" and v == opening_id for t in before for k, v in t.get("ttags", [])):
                    raise ValueError("No generated opening entry is available; operator reconciliation is required.")
                opening = editing.select_transaction(before, ext_id=jd.opening_id(connector_id, external_account_id))
                name, lines, lo, hi = editing.source(ledger, files, opening)
                postings = editing.structured_postings(opening, quantities[opening["tindex"]])
                if (
                    len(postings) != 2
                    or postings[0]["account"] != link["ledger_account"]
                    or postings[1]["account"] != jd.OPENING
                    or len(postings[0]["amounts"]) != 1
                ):
                    raise ValueError("The opening balance was customized; operator reconciliation is required.")
                old_amount = Decimal(postings[0]["amounts"][0]["amount"])

                def render(date, amount):
                    return format_transaction(
                        date,
                        opening["tdescription"],
                        [(link["ledger_account"], jd.money(amount, currency)), (jd.OPENING, "")],
                        tags={"ext_id": jd.opening_id(connector_id, external_account_id), "connector": connector_id},
                        status="*",
                    )

                if "".join(lines[lo:hi]).strip() != render(opening["tdate"], old_amount).strip():
                    raise ValueError("The opening balance was customized; operator reconciliation is required.")
                balance_before = jd.ledger_balance(ledger, link["ledger_account"], currency, as_of=balance_date)
                if balance_before != Decimal(account["balance"]):
                    raise ValueError("Reconcile the existing statement balance before recovering history.")
                with localcontext() as precision:
                    precision.prec = 60
                    amount = old_amount - sum((t.amount for t in applied.values()), Decimal(0))
                opening_date = min(
                    dt.date.fromisoformat(opening["tdate"]),
                    min(t.posted for t in applied.values()) - dt.timedelta(days=1),
                )
                lines[lo:hi] = [render(opening_date.isoformat(), amount) + "\n"]
                ops = [Replace(name, "".join(lines))]
                grouped = defaultdict(list)
                for transaction in applied.values():
                    grouped[jd.txn_file(connector_id, transaction.posted)].append(
                        jd.format_txn(connector_id, link["ledger_account"], transaction, currency)
                    )
                ops.extend(Append(path, "\n".join(blocks)) for path, blocks in grouped.items())
                batch.apply(ops)
                if jd.ledger_balance(ledger, link["ledger_account"], currency, as_of=balance_date) != balance_before:
                    raise LedgerError("recovery changed the linked balance; all writes rolled back")
                after = editing.raw_transactions(ledger)

                def untouched(transactions):
                    ignored = {*applied, jd.opening_id(connector_id, external_account_id)}

                    def content(t):
                        value = editing.semantic(t)
                        for posting in value["tpostings"]:
                            posting.pop("ptransaction_", None)
                        return value

                    return Counter(
                        json.dumps(content(t), sort_keys=True)
                        for t in transactions
                        if not any(k == "ext_id" and v in ignored for k, v in t.get("ttags", []))
                    )

                if len(after) != len(before) + len(applied) or untouched(before) != untouched(after):
                    raise LedgerError("recovery changed unrelated transactions; all writes rolled back")
            final_revision = editing.snapshot(ledger)[1]
        # Journal IDs recover the index after a crash between the atomic write and this rebuild.
        index_pending = False
        try:
            service._recover_book(context, connector_id)
        except Exception:
            logging.getLogger("tally.sync").exception("Deposit recovery committed; rebuilding the index is pending")
            index_pending = True
        result = {
            "applied": list(applied),
            "skipped_already_present": skipped,
            "revision": final_revision,
            "balance_date": balance_date.isoformat(),
            "opening_reconciled": bool(applied),
            "commit": batch.result.commit,
            "index_rebuild_pending": index_pending,
        }
        if index_pending:
            result["warning"] = (
                "Deposit entries are in the journal, but the dedup index rebuild failed. Run sync_feed to rebuild it; do not import again under different IDs."
            )
        return result
