"""Narrow, validated deletions. Callers own the writer batch and any sync bookkeeping."""

import re

from .editing import raw_transactions, snapshot, source
from .models import LedgerError
from .writer import Replace


def semantic(transaction):
    """Ignore parser locations and indices, which move when an entry is removed."""
    value = {k: v for k, v in transaction.items() if k not in {"tsourcepos", "tindex"}}
    value["tpostings"] = []
    for posting in transaction["tpostings"]:
        p = {k: v for k, v in posting.items() if k != "ptransaction_"}
        if p.get("poriginal"):
            p["poriginal"] = {k: v for k, v in p["poriginal"].items() if k != "ptransaction_"}
        if p.get("pbalanceassertion"):
            p["pbalanceassertion"] = {k: v for k, v in p["pbalanceassertion"].items() if k != "baposition"}
        value["tpostings"].append(p)
    return value


def delete_transaction_in_batch(batch, transaction_id: int, expected_revision: str):
    if type(transaction_id) is not int or transaction_id < 1:
        raise LedgerError("transaction_id must be a positive integer from inspect_transactions")
    ledger = batch._writer.ledger
    files, revision = snapshot(ledger)
    if revision != expected_revision:
        raise LedgerError("book changed; inspect_transactions again before deleting")
    before = raw_transactions(ledger)
    target = next((t for t in before if t["tindex"] == transaction_id), None)
    if target is None:
        raise LedgerError("transaction not found; inspect_transactions again")
    name, lines, lo, hi = source(ledger, files, target)
    if name.endswith("assertions.journal") or any(p.get("pbalanceassertion") for p in target["tpostings"]):
        raise LedgerError("balance assertions must be changed through the feed/statement tools")
    del lines[lo:hi]
    batch.apply([Replace(name, "".join(lines))], check_assertions=False)
    if [semantic(t) for t in raw_transactions(ledger)] != [semantic(t) for t in before if t is not target]:
        raise LedgerError("deletion would change another transaction; no changes were saved")
    return target


def delete_account_in_batch(batch, account: str):
    ledger = batch._writer.ledger
    files, _ = snapshot(ledger)
    names = set(ledger.account_names()) | set(ledger.account_names(declared_only=True))
    if account not in names:
        raise LedgerError("account not found in this book")
    if any(n.startswith(account + ":") for n in names):
        raise LedgerError("account has child accounts; remove only an unused leaf account")
    before = raw_transactions(ledger)
    if any(p["paccount"] == account for t in before for p in t["tpostings"]):
        raise LedgerError("account has activity or balance checks, even if its balance is zero; history is preserved")
    token = re.compile(r"^account[ \t]+" + re.escape(account) + r"(?:[ \t]*;.*)?[ \t]*$")
    ops = []
    for name, text in files.items():
        if re.search(r"^(?:apply\b|alias\b|=|~|comment\b)", text, re.M):
            raise LedgerError("account deletion does not support aliases, automatic postings or context directives")
        lines, skipping = [], False
        for line in text.splitlines(keepends=True):
            if token.fullmatch(line.rstrip("\n")):
                skipping = True
                continue
            if skipping and line[:1].isspace() and line.strip():
                continue  # declaration metadata, never a transaction
            skipping = False
            lines.append(line)
        updated = "".join(lines)
        if updated != text:
            ops.append(Replace(name, updated))
    batch.apply(ops)
    after_names = set(ledger.account_names()) | set(ledger.account_names(declared_only=True))
    if after_names != names - {account} or [semantic(t) for t in raw_transactions(ledger)] != [
        semantic(t) for t in before
    ]:
        raise LedgerError("unsupported account syntax; no changes were saved")
