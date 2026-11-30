"""Lossless account-token rewriting for the journal syntax emitted by tally."""

import re
from dataclasses import replace

from .models import LedgerError
from .writer import Replace


def renamed(name: str | None, old: str, new: str) -> str | None:
    if name == old or (name and name.startswith(old + ":")):
        return new + name[len(old) :]
    return name


def rename_in_batch(batch, old: str, new: str) -> list[str]:
    """Caller holds the writer lock; validate before writing and verify all parsed postings afterward."""
    ledger = batch._writer.ledger
    names = set(ledger.account_names()) | set(ledger.account_names(declared_only=True))
    affected = {n for n in names if renamed(n, old, new) != n}
    if not affected:
        raise LedgerError(f"Account {old!r} does not exist")
    if any(n == new or n.startswith(new + ":") for n in names - affected):
        raise LedgerError(f"Account {new!r} already exists; choose an unused path")
    before = ledger.transactions()
    expected = [
        replace(t, postings=[replace(p, account=renamed(p.account, old, new)) for p in t.postings]) for t in before
    ]
    ops = []
    # Match account declarations and posting tokens only, never descriptions, amounts or provenance tags.
    token = re.compile(
        r"^(account[ \t]+|[ \t]+(?:[*!][ \t]+)?[\[(]?)(" + re.escape(old) + r")(?=:|[\])]|[ \t]{2}|\t|$)"
    )
    for filename in ledger.run("files").splitlines():
        path = ledger.journal_dir / filename
        path = path.resolve()
        if not path.is_relative_to(ledger.journal_dir.resolve()):
            raise LedgerError("Cannot rename accounts in journal includes outside this book's directory")
        text = path.read_text(encoding="utf-8")
        # Context-changing directives need an hledger-aware editor, not a textual token replacement.
        if re.search(r"^(?:apply account\b|alias\b|apply alias\b|=|~)", text, re.MULTILINE):
            raise LedgerError("Account rename does not support aliases, automatic postings or account prefixes")
        lines = []
        transaction = False
        for line in text.splitlines(keepends=True):
            if line and not line[0].isspace() and not line.startswith((";", "#")):
                transaction = bool(re.match(r"[0-9]{4}[-/.][0-9]", line))
            if transaction or line.startswith("account "):
                line = token.sub(lambda m: m[1] + new, line)
            lines.append(line)
        updated = "".join(lines)
        if updated != text:
            ops.append(Replace(str(path.relative_to(ledger.journal_dir.resolve())), updated))
    batch.apply(ops)
    after_names = set(ledger.account_names()) | set(ledger.account_names(declared_only=True))
    if ledger.transactions() != expected or after_names != {renamed(n, old, new) for n in names}:
        raise LedgerError("This journal uses account syntax that cannot be renamed safely; no changes were saved")
    return sorted(affected)
