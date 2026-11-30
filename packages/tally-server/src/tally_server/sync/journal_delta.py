"""Turn a connector Snapshot into journal operations.

Pure-ish: needs the ledger only to read current balances. Nothing here writes.
"""

from __future__ import annotations

import datetime as dt
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from decimal import Decimal, localcontext

from tally_connectors.base import BalancePoint, ConnectorError, ConnectorWarning, ExternalAccount, ExternalTxn, Snapshot
from tally_core.editing import structured_postings
from tally_core.imports import balanced_postings
from tally_core.ledger import Ledger
from tally_core.models import LedgerError
from tally_core.writer import Append, Replace, format_transaction

UNCLASSIFIED = "equity:unclassified"
OPENING = "equity:opening-balances"


def ext_id(connector_id: str, txn_id: str) -> str:
    return f"{connector_id}:{txn_id}"


def opening_id(connector_id: str, external_id: str) -> str:
    return f"{connector_id}:opening:{external_id}"


def valuation_id(connector_id: str, external_id: str, date: dt.date) -> str:
    return f"{connector_id}:valuation:{external_id}:{date.isoformat()}"


def txn_file(connector_id: str, date: dt.date) -> str:
    return f"imports/{connector_id}/{date.isoformat()[:7]}.journal"


def dated_check(state: dict) -> tuple[str, str] | None:
    """The latest balance not known to carry a stand-in date. An undated refresh replaces last_balance, not this.

    A legacy row (NULL flag) or a legacy assertion may still hold a fallback date; nothing records which (#198, #204).
    """
    if state.get("last_balance_date_reported") != 0 and state.get("last_balance") and state.get("last_balance_date"):
        return state["last_balance_date"], state["last_balance"]
    if state.get("dated_balance_date") and state.get("dated_balance"):
        return state["dated_balance_date"], state["dated_balance"]
    if state.get("last_asserted_date") and state.get("last_asserted_balance"):
        return state["last_asserted_date"], state["last_asserted_balance"]
    return None


def confirms_opening(state: dict, date: str) -> bool:
    """Whether a balance agreeing on this date can confirm an undated opening: one from before it doesn't include it."""
    opening = state.get("opening_undated")
    return not opening or date >= opening


def assertions_file(connector_id: str) -> str:
    return f"imports/{connector_id}/assertions.journal"


def quantum(currency: str) -> Decimal:
    """Smallest unit of a currency: cents, or satoshis for BTC."""
    if currency.upper() == "BTC":
        return Decimal("0.00000001")
    if currency.upper() in {"BHD", "JOD", "KWD", "OMR", "TND"}:
        return Decimal("0.001")
    return Decimal("0.01")


def money(amount: Decimal, currency: str) -> str:
    q = round_balance(amount, currency)
    places = max(2, -q.normalize().as_tuple().exponent)
    if currency.upper() == "USD":
        return f"$-{abs(q):,.{places}f}" if q < 0 else f"${q:,.{places}f}"
    if currency.upper() == "BTC":
        return f"{q:.{max(8, -q.as_tuple().exponent)}f} BTC"
    return f"{q:,.{places}f} {currency.upper()}"


def round_balance(amount: Decimal, currency: str) -> Decimal:
    # Lightning balances may contain millisatoshis. Keep every BTC digit supplied by the source.
    with localcontext() as ctx:
        ctx.prec = 60
        unit = (
            min(quantum(currency), Decimal(1).scaleb(amount.normalize().as_tuple().exponent))
            if currency.upper() == "BTC"
            else quantum(currency)
        )
        return amount.quantize(unit)


def ledger_balance(ledger: Ledger, account: str, currency: str, *, as_of: dt.date | None = None) -> Decimal:
    """Balance of exactly `account` (no children) in `currency`, through `as_of` inclusive."""
    end = (as_of + dt.timedelta(days=1)).isoformat() if as_of else None
    # Parse hledger's decimal CSV directly: float balances can erase a millisatoshi beside a large holding.
    rows = ledger._csv(
        "balance",
        "-N",
        "--layout=bare",
        "--flat",
        "-c",
        "1.00000000000 BTC",
        f"acct:^{re.escape(account)}$",
        *(["-e", end] if end else []),
    )
    want = "$" if currency.upper() == "USD" else currency.upper()
    total = Decimal("0")
    for row in rows:
        if row["commodity"] == want:
            total += Decimal(row["balance"].replace(",", ""))
    return round_balance(total, currency)


def opening_effect_date(ledger: Ledger, opening: str, account: str) -> str | None:
    """Last date the opening moves `account`, by the posting dates `ledger_balance` counts rather than the header's."""
    rows = ledger._csv("register", f"tag:ext_id=^{re.escape(opening)}$", f"acct:^{re.escape(account)}$")
    return max((row["date"] for row in rows), default=None)


@dataclass
class AccountPlan:
    external_id: str
    ledger_account: str
    account: ExternalAccount
    new_txns: list[ExternalTxn] = field(default_factory=list)
    skipped: int = 0
    pending: list[ExternalTxn] = field(default_factory=list)
    opening: Decimal | None = None
    opening_date: dt.date | None = None
    assert_balance: bool = True
    valuation_account: str | None = None
    valuations: list[tuple[dt.date, Decimal]] = field(default_factory=list)  # adjustments written this run
    possible_duplicates: int = 0  # rows that look like transactions another import wrote to the same account
    new_duplicates: int = 0  # of those, rows this run writes
    deleted_held: int = 0  # rows someone deleted that the source still holds unchanged; never written (#174)
    source_changed: list[str] = field(default_factory=list)  # unreviewed changes to imported rows; never written (#212)
    opening_held: bool = False  # the first sync's opening is waiting, and valuations with it (#240)
    opening_stuck: str | None = None  # why it can't be worked out and the ways out; None while an overlap is why

    def summary(self) -> dict:
        extra = {"possible_duplicates": self.possible_duplicates} if self.possible_duplicates else {}
        if self.deleted_held:
            extra["deleted_held"] = self.deleted_held
        if self.source_changed:
            extra["source_changed"] = self.source_changed
        if self.opening_stuck:
            extra["opening_stuck"] = self.opening_stuck
        return {
            "external_id": self.external_id,
            "ledger_account": self.ledger_account,
            "name": f"{self.account.institution} {self.account.name}",
            "new": len(self.new_txns),
            "skipped": self.skipped,
            "pending": len(self.pending),
            "opening": None if self.opening is None else str(self.opening),
            "balance": str(self.account.balance) if self.account.balance_reported else None,
            "balance_date": self.account.balance_date.isoformat(),
            "currency": self.account.currency,
            "valuations": len(self.valuations),
            **extra,
        }


@dataclass
class Delta:
    connector_id: str
    plans: list[AccountPlan]
    ops: list[Append | Replace]
    imported: list[tuple[str, str]]  # (ext txn id incl. connector prefix, journal file)
    unmapped: list[ExternalAccount]
    warnings: list[str] = field(default_factory=list)
    caveats: list[ConnectorWarning] = field(default_factory=list)  # reviewable, retained across runs
    matches: list[tuple[str, str]] = field(default_factory=list)  # (deleted ext id, new ext id flagged against it)
    # ext id -> (posted, amount, currency, journal file, entry)
    source_rows: dict[str, tuple[str, str, str, str, str, str]] = field(default_factory=dict)

    @property
    def preview(self) -> str:
        parts = []
        for op in self.ops:
            parts.append(f"### {op.relpath} ({'replace' if isinstance(op, Replace) else 'append'})\n{op.text}")
        return "\n".join(parts)


DUPLICATE_CODE = "possible_duplicate"
DELETED_ROW_CODE = "deleted_row_still_in_source"
DELETED_ROW_SHIFTED_CODE = "deleted_row_position_changed"
MATCHES_DELETED_CODE = "matches_deleted_row"
SOURCE_CHANGED_CODE = "source_row_changed"
UNDATED_BALANCE_CODE = "balance_date_missing"
UNREPORTED_BALANCE_CODE = "balance_missing"


def _family(source_id: str) -> str:
    """A source ID without the suffix that tells identical rows within one export apart (`abc-2` -> `abc`)."""
    return re.sub(r"-\d+$", "", source_id)


def _families(ext: str) -> set[str]:
    """Families an existing `ext_id` may share with a new row: everything after the connector, and for
    file-style IDs (`<connector>:<account folder>:<row>`) also the row part alone, so the same statement row
    reached through two account folders matches."""
    rest = ext.split(":", 1)[-1]
    return {_family(rest), _family(rest.split(":", 1)[-1])}


def _deleted_key(account: str | None, posted: str, amount, currency: str | None) -> tuple:
    return account, posted, currency, round_balance(Decimal(amount), currency or "USD")


def _deleted_row_unchanged(row: dict, t: ExternalTxn, currency: str) -> bool:
    if not row["source_known"]:  # the entry may have been edited, so a difference proves nothing: hold on the ID
        return True
    return _deleted_key(None, row["posted"], row["amount"], row["currency"]) == _deleted_key(
        None, t.posted.isoformat(), t.amount, currency.upper()
    )


def _code_history(
    connector_id: str, acct: ExternalAccount, index, sources: dict[str, dict], tombstones: dict[str, dict]
) -> tuple[set[str], set[str]]:
    """The codes the file or the recorded rows show repeating, and the known IDs that neither speaks for."""
    in_file = [t for t in [*acct.transactions, *acct.zero_rows] if t.base_id]
    repeated = {t.base_id for t in in_file if t.id != t.base_id}
    spoken_for = {ext_id(connector_id, t.id) for t in in_file}
    known = {*index, *sources, *tombstones}
    for eid in known:
        # An ID can hold one code, be deleted, then come back under another, and neither record is the whole history.
        for base in filter(None, (sources.get(eid, {}).get("base_id"), tombstones.get(eid, {}).get("base_id"))):
            spoken_for.add(eid)
            if eid != ext_id(connector_id, base):
                repeated.add(base)
    return repeated, known - spoken_for


def _repeats_a_code(connector_id: str, t: ExternalTxn, repeated: set[str], unattributed: set[str]) -> bool:
    """Whether this row's ID is a position among rows sharing a code. A row imported before its code was kept has only
    its ID's spelling to go on, so that counts: a correct row held and named costs less than a wrong entry (#226)."""
    if not t.base_id:
        return False
    if t.base_id in repeated:
        return True
    numbered = re.compile(re.escape(ext_id(connector_id, t.base_id)) + r"-\d+")
    return any(numbered.fullmatch(eid) for eid in unattributed)


def _reordered_codes(
    connector_id: str, acct: ExternalAccount, index, sources: dict[str, dict], deleted: dict[str, dict]
) -> set[str]:
    """Repeated codes are told apart by position, so a code's recorded rows holding the same values in another order
    only moved. A deleted row still holds its place among them (#226). Removing one shifts the rest, which can't be
    told from a correction, and neither can files that disagree about the code's rows, so those don't count."""
    was: dict[str, Counter] = {}
    now: dict[str, Counter] = {}
    for t in [*acct.transactions, *acct.zero_rows]:
        eid = ext_id(connector_id, t.id)
        row = sources.get(eid) if eid in index else deleted[eid] if deleted.get(eid, {}).get("source_known") else None
        if t.base_id and row:
            was.setdefault(t.base_id, Counter())[_deleted_key(None, row["posted"], row["amount"], row["currency"])] += 1
            key = _deleted_key(None, t.posted.isoformat(), t.amount, acct.currency.upper())
            now.setdefault(t.base_id, Counter())[key] += 1
    disputed = {t.base_id for t in [*acct.transactions, *acct.zero_rows] if t.other_versions}
    return {code for code, rows in was.items() if rows == now[code] and code not in disputed}


def _source_change(row: dict | None, t: ExternalTxn, currency: str) -> str | None:
    """How the source's date or amount for a row differs from what it said at import, if it does. With no record
    of the import, only the source's own files can disagree, so the row being imported is what they differ from."""
    row = row or {"posted": t.posted.isoformat(), "amount": str(t.amount), "currency": currency.upper()}
    was = _deleted_key(None, row["posted"], row["amount"], row["currency"])
    described = []
    for posted, amount in [(t.posted, t.amount), *t.other_versions]:
        now = _deleted_key(None, posted.isoformat(), amount, currency.upper())
        if was == now:
            continue
        changes = []
        if row["posted"] != posted.isoformat():
            changes.append(f"date {row['posted']} to {posted.isoformat()}")
        if was[2:] != now[2:]:
            changes.append(f"amount {money(Decimal(row['amount']), row['currency'])} to {money(amount, currency)}")
        described.append(", ".join(changes))
    return "; ".join(described) or None


def without_deleted_rows(connector_id: str, acct: ExternalAccount, deleted: dict[str, dict]) -> ExternalAccount:
    rows = [t for t in acct.transactions if not t.pending]
    at_deleted_id = [t for t in rows if ext_id(connector_id, t.id) in deleted]
    unchanged = [
        t for t in at_deleted_id if _deleted_row_unchanged(deleted[ext_id(connector_id, t.id)], t, acct.currency)
    ]
    gone = sum((t.amount for t in unchanged), Decimal(0))
    # A repeated code's rows can shift under a deleted ID. The deleted row left the balance if the code still holds its
    # values anywhere, and whatever its ID holds now is another row that is still counted (#226).
    values = Counter(
        (t.base_id, t.posted.isoformat(), round_balance(t.amount, acct.currency)) for t in rows if t.base_id
    )
    values.subtract(
        (t.base_id, t.posted.isoformat(), round_balance(t.amount, acct.currency)) for t in unchanged if t.base_id
    )
    for t in at_deleted_id:
        row = deleted[ext_id(connector_id, t.id)]
        key = (t.base_id, row["posted"], round_balance(Decimal(row["amount"] or 0), acct.currency))
        if t not in unchanged and values[key] > 0:
            values[key] -= 1
            gone += Decimal(row["amount"])
    return acct.model_copy(update={"balance": acct.balance - gone}) if gone else acct


class _ImportedRows:
    """Imported rows posted to each ledger account, bucketed by family, date and commodity. Rebuilt from the
    journal on every run, so a duplicate stays flagged until someone removes it."""

    def __init__(self, ledger: Ledger):
        self.ledger = ledger
        self.accounts: dict[str, dict[tuple[str, str, str], list[tuple[Decimal, str]]]] | None = None
        self.added: set[str] = set()

    def _load(self) -> dict[str, dict[tuple[str, str, str], list[tuple[Decimal, str]]]]:
        if self.accounts is None:
            self.accounts = {}
            for t in self.ledger.transactions("tag:ext_id"):
                ext = t.tags.get("ext_id") or ""
                if ":opening:" in ext or ":valuation:" in ext:
                    continue
                for p in t.postings:
                    for a in p.amounts:
                        self._put(p.account, ext, t.date, a.commodity, Decimal(repr(a.quantity)))
        return self.accounts

    def _put(self, account: str, ext: str, date: str, commodity: str, amount: Decimal) -> None:
        buckets = self.accounts.setdefault(account, {})
        for fam in _families(ext):
            buckets.setdefault((fam, date, commodity), []).append((amount, ext))

    def add(self, account: str, ext: str, date: dt.date, currency: str, amount: Decimal) -> None:
        """A row this run is about to write."""
        self._load()
        self.added.add(ext)
        self._put(account, ext, date.isoformat(), "$" if currency.upper() == "USD" else currency.upper(), amount)

    def duplicates(self, account: str, source: str) -> dict[str, str]:
        """ext_id -> date of rows from `source` (an ext_id prefix) in `account` with the same family, date and
        amount as a row another source wrote there, at most one per such row."""
        found: dict[str, str] = {}
        for (_, date, commodity), rows in self._load().get(account, {}).items():
            currency = "USD" if commodity == "$" else commodity
            # hledger reports floats: compare at the currency's precision.
            mine: dict[Decimal, list[str]] = {}
            theirs: dict[Decimal, int] = {}
            for value, ext in rows:
                amount = round_balance(value, currency)
                if ext.startswith(source):
                    mine.setdefault(amount, []).append(ext)
                else:
                    theirs[amount] = theirs.get(amount, 0) + 1
            for amount, exts in mine.items():
                found.update((ext, date) for ext in sorted(exts)[: theirs.get(amount, 0)])
        return found

    def overlap(
        self, account: str, source: str, widest: list[tuple[dt.date, Decimal, set[str]]], sources: dict[str, dict]
    ) -> dict[str, str]:
        """ext_id -> date of rows from `source` beyond what any one file holds at a date and amount. Nothing in the
        IDs links these rows, so the count is the evidence: a second set of IDs for the same statement rows (#240).
        A row counts as what its file said, so editing, splitting or moving it doesn't stand in for a review."""
        held: dict[tuple[str, Decimal], set[str]] = {}
        for name, buckets in self._load().items():  # a row moved to another account is still in the book
            for (_, date, commodity), rows in buckets.items():
                for value, ext in rows:
                    if not ext.startswith(source):
                        continue
                    # What's known about a row this run writes describes the one it replaces.
                    if (row := sources.get(ext)) and ext not in self.added:
                        key = (row["posted"], round_balance(Decimal(row["amount"]), row["currency"]))
                        held.setdefault(key, set()).add(ext)
                    elif name == account:
                        amount = round_balance(value, "USD" if commodity == "$" else commodity)
                        held.setdefault((date, amount), set()).add(ext)
        found: dict[str, str] = {}
        for posted, amount, in_widest in widest:
            date = posted.isoformat()
            book = held.get((date, amount), set())
            extra = len(book) - len(in_widest)
            if extra > 0:
                found.update((ext, date) for ext in sorted(book - in_widest)[:extra])
        return found


def build_delta(
    connector_id: str,
    snapshot: Snapshot,
    links: dict[str, dict],
    index: set[str],
    ledger: Ledger,
    *,
    run_id: int | None,
    dismissed: frozenset[str] = frozenset(),
    deleted: dict[str, dict] | None = None,
    sources: dict[str, dict] | None = None,
    held_openings: dict[str, str | None] | None = None,
) -> Delta:
    """`links`: external_id -> account_links row (only status='mapped' rows matter). `index`: imported ext ids.
    `dismissed`: ext ids whose possible-duplicate caveat a person reviewed; they no longer block "reconciled".
    `deleted`: ext id -> deleted_imports row, for statement rows someone removed from this book.
    `sources`: ext id -> import_sources row, what a file said about each row when it was imported.
    `held_openings`: external id -> why, of first syncs whose opening is still held; None if an overlap is the reason."""

    def flag_source_change(
        plan: AccountPlan, acct: ExternalAccount, eid: str, t: ExternalTxn, source: dict | None, reordered=frozenset()
    ):
        # A new change is a new item, so reviewing one change does not hide the next.
        moved = t.base_id in reordered
        change = _source_change(source, t, acct.currency) if not moved and (source or t.other_versions) else None
        if not change:
            return
        item = f"{eid}: {change}"
        if item not in dismissed:
            plan.source_changed.append(item)
        caveats.append(
            ConnectorWarning(
                title="Imported rows changed in the source",
                code=SOURCE_CHANGED_CODE,
                message=(
                    f"The source files give a different date or amount, in the row's own file or in another file "
                    f"with the same ID, for rows imported to {plan.ledger_account}. Sync did not apply these "
                    "changes. Check the current entries, fix any that are wrong, then mark these reviewed"
                ),
                item_id=item,
                external_account_id=acct.id,
                date=t.posted,
            )
        )

    plans: list[AccountPlan] = []
    unmapped: list[ExternalAccount] = []
    ops: list[Append | Replace] = []
    imported: list[tuple[str, str]] = []
    warnings: list[str] = []
    appends_by_file: dict[str, list[str]] = {}
    imported_rows = _ImportedRows(ledger)
    overlaps: dict[str, dict[str, str]] = {}
    caveats: list[ConnectorWarning] = []
    tombstones = deleted or {}
    deleted = {eid: row for eid, row in tombstones.items() if eid not in index}
    matches: list[tuple[str, str]] = []
    matched: dict[str, set[str]] = {}
    source_rows: dict[str, tuple[str, str, str, str, str, str]] = {}
    # A PayPal row may change P -> S without changing its economic identity. The original journal tag holds a
    # fingerprint of the immutable fields, so an incompatible revision cannot be silently skipped by ext_id.
    paypal_rows = (
        {t.tags.get("ext_id"): t.tags for t in ledger.transactions("tag:paypal_identity")}
        if any(t.tags.get("paypal_identity") for a in snapshot.accounts for t in a.transactions)
        else {}
    )

    for acct in snapshot.accounts:
        link = links.get(acct.id)
        if not link or link.get("status") != "mapped" or not link.get("ledger_account"):
            unmapped.append(acct)
            continue
        plan = AccountPlan(
            acct.id,
            link["ledger_account"],
            acct,
            assert_balance=bool(link.get("assert_balance", 1)),
            valuation_account=link.get("valuation_account") or None,
        )
        hist = dt.date.fromisoformat(link["history_start"]) if link.get("history_start") else None
        # Dated statement balances (earliest first). The opening balance is seeded from the first one and, when a
        # valuation account is set, every later one gets its market-value adjustment. Connectors that only report
        # the current balance contribute a single point.
        points = [p for p in acct.balance_history if not hist or p.date >= hist] or [
            BalancePoint(date=acct.balance_date, balance=acct.balance)
        ]
        reordered = _reordered_codes(connector_id, acct, index, sources or {}, deleted)
        repeated, unattributed = _code_history(connector_id, acct, index, sources or {}, tombstones)
        position_held = False
        for t in sorted(acct.transactions, key=lambda t: (t.posted, t.id)):
            if t.pending:
                plan.pending.append(t)
                continue
            if hist and t.posted < hist:
                continue
            eid = ext_id(connector_id, t.id)
            status = t.tags.get("paypal_status")
            if status in ("D", "V"):
                if eid not in index:
                    if status == "D":
                        if not t.id.endswith(":fee"):
                            warnings.append(f"{eid}: PayPal denied an unimported row; no journal entry was made")
                        plan.skipped += 1
                        continue
                    raise ConnectorError(f"{eid}: reversed PayPal row was never imported; inspect its money movement")
                prior = paypal_rows.get(eid, {})
                if prior.get("paypal_identity") != t.tags.get("paypal_identity"):
                    raise ConnectorError(
                        f"{eid}: PayPal immutable amount, currency, code or date changed; inspect the source"
                    )
                if status == "D" and prior.get("paypal_status") == "P":
                    raise ConnectorError(
                        f"{eid}: imported pending PayPal row was later denied; repair its journal entry"
                    )
                if not t.id.endswith(":fee"):
                    warnings.append(
                        f"{eid}: PayPal marked the imported row {status}; check for a separate reversal row"
                    )
                plan.skipped += 1
                continue
            if eid in index:
                fingerprint = t.tags.get("paypal_identity")
                if fingerprint and paypal_rows.get(eid, {}).get("paypal_identity") != fingerprint:
                    raise ConnectorError(
                        f"{eid}: PayPal immutable amount, currency, code or date changed; inspect the source"
                    )
                plan.skipped += 1
                flag_source_change(plan, acct, eid, t, (sources or {}).get(eid), reordered)
                continue
            if eid in deleted and _deleted_row_unchanged(deleted[eid], t, acct.currency):
                # Unchanged means this is the row someone removed. A changed one is the corrected re-import.
                plan.deleted_held += 1
                caveats.append(
                    ConnectorWarning(
                        title="Deleted rows still in the source",
                        code=DELETED_ROW_CODE,
                        message=(
                            f"These rows were deleted from {plan.ledger_account} but are still in its source files, "
                            "so they were not imported again. Mark them reviewed if they should stay deleted. To bring one "
                            "back, restore it with import_transaction and its exact ID; a change in the file brings "
                            "back only rows whose source was recorded at import"
                        ),
                        item_id=eid,
                        external_account_id=acct.id,
                        date=t.posted,
                    )
                )
                continue
            if eid in deleted and _repeats_a_code(connector_id, t, repeated, unattributed):
                # This ID is a position, so what it holds now may be a sibling that moved, and a corrected row looks the
                # same. A wrong entry is worse than a held one (#226).
                position_held = True
                row = deleted[eid]
                caveats.append(
                    ConnectorWarning(
                        title="Deleted rows now hold other values",
                        code=DELETED_ROW_SHIFTED_CODE,
                        message=(
                            f"These rows were deleted from {plan.ledger_account}. Rows that repeat a code are numbered "
                            "by their order in the file, so each ID now holds other values, which may be another row "
                            "that moved or a correction. Nothing was imported for them. If one is a real correction, "
                            "add it with import_transaction, then mark these reviewed"
                        ),
                        item_id=f"{eid}: {_source_change(row, t, acct.currency)}",
                        external_account_id=acct.id,
                        date=t.posted,
                    )
                )
                continue
            plan.new_txns.append(t)
            flag_source_change(plan, acct, eid, t, None)  # Two files can already disagree about a new row
            if not t.memo_only:
                imported_rows.add(plan.ledger_account, eid, t.posted, acct.currency, t.amount)
            f = txn_file(connector_id, t.posted)
            entry = format_txn(connector_id, plan.ledger_account, t, acct.currency)
            source_rows[eid] = (t.posted.isoformat(), str(t.amount), acct.currency.upper(), f, entry, t.base_id)
            appends_by_file.setdefault(f, []).append(entry)
            imported.append((eid, f))
        for z in acct.zero_rows:
            eid = ext_id(connector_id, z.id)
            if eid in index and not (hist and z.posted < hist):
                flag_source_change(plan, acct, eid, z, (sources or {}).get(eid), reordered)

        # A balance can't explain rows that may be in the book twice, and either entry would hide them.
        overlaps[acct.id] = imported_rows.overlap(
            plan.ledger_account,
            f"{ext_id(connector_id, acct.id)}:",
            [
                (posted, round_balance(amount, acct.currency), {ext_id(connector_id, i) for i in row_ids})
                for posted, amount, row_ids in acct.widest_file_rows
            ],
            sources or {},
        )
        overlap_open = bool(set(overlaps[acct.id]) - dismissed)

        # First sync for this link: seed an opening balance so the ledger agrees with the bank's first statement.
        oid = opening_id(connector_id, acct.id)
        seed = points[0]
        # A book emptied by deletion isn't a first sync, and seeding from the file would write in the row just held (#226).
        # With no balance from the source there is nothing to seed from (#236).
        plan.opening_held = acct.id in (held_openings or {}) and oid not in index
        plan.opening_stuck = (held_openings or {}).get(acct.id) if plan.opening_held else None
        if oid not in index and plan.assert_balance and not position_held and acct.balance_reported:
            # A balance of zero isn't a first sync if this link has already written rows: a valuation can cancel them
            # exactly, and an opening would then invent the difference.
            prefix = f"{ext_id(connector_id, acct.id)}:"
            kept = []
            if plan.opening_held:
                # The opening is the statement less what these rows put in the account, so it's only right if they still
                # say what their source said. If they don't, an open difference can be recovered and a wrong
                # "reconciled" can't be noticed. A date is taken as the person left it (#240).
                kept, doubt = _held_rows(ledger, plan, prefix, sources or {}, connector_id)
                if plan.source_changed:
                    doubt = doubt or "the source files now give different values for rows already imported"
                first_sync = not doubt
                plan.opening_stuck = None
                if not overlap_open and doubt:
                    through = ledger_balance(ledger, plan.ledger_account, acct.currency, as_of=seed.date)
                    through += sum((t.amount for t in plan.new_txns if t.posted <= seed.date), Decimal("0"))
                    if round_balance(through, acct.currency) == round_balance(seed.balance, acct.currency):
                        plan.opening_held = False  # someone has made the book agree: there is nothing left to work out
                    else:
                        plan.opening_stuck = _opening_stuck(plan, doubt, seed)
                        warnings.append(plan.opening_stuck)
                plan.opening_held = plan.opening_held and (overlap_open or bool(doubt))
            else:
                existing = ledger_balance(ledger, plan.ledger_account, acct.currency)
                if existing == 0:
                    kept = _held_rows(ledger, plan, prefix, sources or {}, connector_id)[0]
                first_sync = existing == 0 and not kept
                plan.opening_held = first_sync and overlap_open
            if first_sync and not overlap_open:
                imported_sum = sum((t.amount for t in plan.new_txns if t.posted <= seed.date), Decimal("0"))
                imported_sum += sum((amount for posted, amount in kept if posted <= seed.date), Decimal("0"))
                opening = round_balance(seed.balance - imported_sum, acct.currency)
                first = min([t.posted for t in plan.new_txns] + [posted for posted, _ in kept], default=seed.date)
                plan.opening = opening
                plan.opening_date = min(first - dt.timedelta(days=1), seed.date)
                if opening != 0:
                    f = txn_file(connector_id, plan.opening_date)
                    block = format_transaction(
                        plan.opening_date.isoformat(),
                        f"Opening balance: {acct.institution} {acct.name}",
                        [(plan.ledger_account, money(opening, acct.currency)), (acct.opening_account or OPENING, "")],
                        tags={"ext_id": oid, "connector": connector_id},
                        status="*",
                    )
                    appends_by_file.setdefault(f, []).insert(0, block)
                    imported.append((oid, txn_file(connector_id, plan.opening_date)))

        # A substituted date says nothing about when the balance was true, so it can't justify an adjustment or a
        # balance check (#198). A sum of the rows isn't a statement: the only difference it can show is a row that
        # changed or left the file, and that isn't a market move (#234). An adjustment would also write in a row just
        # held (#226).
        if (
            plan.valuation_account
            and acct.balance_date_reported
            and not acct.balance_from_rows
            and not position_held
            and not overlap_open
            and not plan.opening_held
        ):
            _plan_valuations(connector_id, plan, points, index, ledger, appends_by_file, imported, warnings)
        if plan.assert_balance and not acct.balance_reported:
            caveats.append(
                ConnectorWarning(
                    title="Balance not reported",
                    code=UNREPORTED_BALANCE_CODE,
                    message=(
                        f"The feed returned transactions for {plan.ledger_account} but no balance, so this sync "
                        "imported its transactions and made no new balance check. New checks return when the feed "
                        "reports a balance"
                    ),
                    item_id=ext_id(connector_id, acct.id),
                    external_account_id=acct.id,
                )
            )
        elif plan.assert_balance and not acct.balance_date_reported:
            caveats.append(
                ConnectorWarning(
                    title="Balance not checked",
                    code=UNDATED_BALANCE_CODE,
                    message=(
                        f"The feed did not say when {plan.ledger_account}'s balance was reported, so this sync "
                        "imported its transactions and made no new balance check from it. New checks return when the "
                        "feed reports a date"
                    ),
                    item_id=ext_id(connector_id, acct.id),
                    external_account_id=acct.id,
                )
            )
        plans.append(plan)

    # A re-minted ID hides a row from the check above. It may also be a corrected row, so write it and say so. The
    # pairing is kept so only that row stays flagged: the other family has the same date and amount and must not be.
    available: dict[tuple, list[str]] = {}
    for eid, row in deleted.items():
        if row["amount"] is not None and row["matched_ext_id"] not in index:
            key = _deleted_key(row["ledger_account"], row["posted"], row["amount"], row["currency"])
            available.setdefault(key, []).append(eid)
    for plan in plans:
        flagged = [
            (row["matched_ext_id"], dt.date.fromisoformat(row["posted"]))
            for row in tombstones.values()
            if row["matched_ext_id"] in index and row["ledger_account"] == plan.ledger_account
        ]
        for t in plan.new_txns:
            eid = ext_id(connector_id, t.id)
            key = _deleted_key(plan.ledger_account, t.posted.isoformat(), t.amount, plan.account.currency.upper())
            if eid not in deleted and available.get(key):
                matches.append((available[key].pop(0), eid))
                flagged.append((eid, t.posted))
        matched[plan.external_id] = {eid for eid, _ in flagged}
        caveats.extend(
            ConnectorWarning(
                title="Matches a deleted row",
                code=MATCHES_DELETED_CODE,
                message=(
                    f"These rows have the same date and amount as rows deleted from {plan.ledger_account}, under a "
                    "different source ID. Delete them if they are the same rows, or mark them reviewed if they are not"
                ),
                item_id=eid,
                external_account_id=plan.external_id,
                date=date,
            )
            for eid, date in flagged
        )

    # After every account's new rows are known, so two accounts importing the same rows in one run both see it.
    for plan in plans:
        # File-style row IDs start with the account folder, so two folders are two sources even on one feed.
        source = f"{ext_id(connector_id, plan.external_id)}:"
        if not any(t.id.startswith(f"{plan.external_id}:") for t in plan.account.transactions):
            source = f"{connector_id}:"
        duplicates = imported_rows.duplicates(plan.ledger_account, source)
        # Every match stays listed until it is removed; reviewing it is how a person dismisses a false positive.
        caveats.extend(
            ConnectorWarning(
                title="Possible duplicates",
                code=DUPLICATE_CODE,
                message=(
                    f"Rows from this account match transactions another import wrote to {plan.ledger_account} "
                    "(same source row, date and amount). Delete the duplicates, or mark them reviewed if they are "
                    "separate transactions"
                ),
                item_id=ext,
                external_account_id=plan.external_id,
                date=dt.date.fromisoformat(day),
            )
            for ext, day in sorted(duplicates.items())
        )
        # A row already flagged as matching a deleted one keeps that more exact reason.
        overlap = {
            e: d
            for e, d in overlaps[plan.external_id].items()
            if e not in duplicates and e not in matched.get(plan.external_id, set())
        }
        caveats.extend(
            ConnectorWarning(
                title="Possible duplicates",
                code=DUPLICATE_CODE,
                message=(
                    f"{plan.ledger_account} holds more rows with this date and amount than any one file does, under "
                    "different IDs. Delete the duplicates, or mark them reviewed if they are separate transactions"
                ),
                item_id=ext,
                external_account_id=plan.external_id,
                date=dt.date.fromisoformat(day),
            )
            for ext, day in sorted(overlap.items())
        )
        open_ = (set(duplicates) | set(overlap) | matched.get(plan.external_id, set())) - dismissed
        plan.possible_duplicates = len(open_)
        plan.new_duplicates = len(open_.intersection(ext_id(connector_id, t.id) for t in plan.new_txns))

    for f in sorted(appends_by_file):
        ops.append(Append(f, "\n".join(appends_by_file[f])))
    return Delta(connector_id, plans, ops, imported, unmapped, warnings, caveats, matches, source_rows)


def _held_rows(
    ledger: Ledger, plan: AccountPlan, source: str, sources: dict[str, dict], connector_id: str
) -> tuple[list[tuple[dt.date, Decimal]], str | None]:
    """Effective date and amount of each posting to this plan's account from rows `source` (an ext_id prefix) already
    wrote, and what, if anything, makes those rows an unsafe basis for an opening: a person's own entry in the account,
    or a row whose total here is neither what it was imported as nor what its file says now. Rows are found across the
    whole ledger, because one moved to another account has no posting left in this one."""
    acct = plan.account
    want = "$" if acct.currency.upper() == "USD" else acct.currency.upper()
    current = {ext_id(connector_id, t.id): t.amount for t in acct.transactions}
    kept, totals, others = [], {}, False
    # hledger's own JSON, because a posting's `; date:` override is what `ledger_balance` counts and `Ledger` drops it.
    # Its quantities round to ten places, so amounts come from the unrounded CSV print, joined posting by posting: a
    # 1,001 msat row is 0.00000001001 BTC and must not read as edited.
    quantities: dict[int, list[dict[str, str]]] = {}
    for row in ledger._csv("print", "--round=none"):
        quantities.setdefault(int(row["txnidx"]), []).append(row)
    unreadable = []
    for t in json.loads(ledger.run("print", "-O", "json") or "[]"):
        ext = dict(t.get("ttags", [])).get("ext_id") or ""
        mine = ext.startswith(source)
        if mine:
            totals.setdefault(ext, Decimal("0"))
        if not any(p["paccount"] == plan.ledger_account for p in t["tpostings"]):
            continue
        try:
            exact = structured_postings(t, quantities.get(t["tindex"], []))
        except LedgerError:  # the exports disagree on this entry: keep its rounded figure, but don't trust it
            unreadable.append(ext or f"{t['tdate']} {t['tdescription']}")
            exact = [
                {
                    "amounts": [
                        {"amount": str(a["aquantity"]["floatingPoint"]), "currency": a["acommodity"]}
                        for a in p["pamount"]
                    ]
                }
                for p in t["tpostings"]
            ]
        for p, q in zip(t["tpostings"], exact, strict=True):
            if p["paccount"] != plan.ledger_account:
                continue
            for a in q["amounts"]:
                if a["currency"] != want:
                    continue
                amount = Decimal(a["amount"])
                if mine:
                    kept.append((dt.date.fromisoformat(p.get("pdate") or t["tdate"]), amount))
                    totals[ext] += amount
                elif amount:  # sync's own balance check posts zero, and moves nothing
                    others = True
    if others:
        return kept, "this account holds entries that did not come from this feed"
    if unreadable:
        return kept, f"the exact amounts of these entries can't be read: {', '.join(unreadable)}"
    changed = []
    for ext, total in sorted(totals.items()):
        said = [current[ext]] if ext in current else []
        said += [Decimal(sources[ext]["amount"])] if ext in sources else []
        if round_balance(total, acct.currency) not in {round_balance(amount, acct.currency) for amount in said}:
            changed.append(ext)
    return kept, f"imported rows no longer match their source: {', '.join(changed)}" if changed else None


def _opening_stuck(plan: AccountPlan, doubt: str, seed: BalancePoint) -> str:
    cur = plan.account.currency
    return (
        f"{plan.ledger_account}: OPENING BALANCE NOT WRITTEN, because {doubt}. Sync cannot work out the opening, so it "
        "wrote none and booked no market-value change, and this account is not reconciled. To fix it, undo that change, "
        f"or enter the opening yourself so the book shows {money(seed.balance, cur)} on {seed.date.isoformat()}, then "
        "sync again"
    )


def _plan_valuations(
    connector_id: str,
    plan: AccountPlan,
    points: list[BalancePoint],
    index: set[str],
    ledger: Ledger,
    appends_by_file: dict[str, list[str]],
    imported: list[tuple[str, str]],
    warnings: list[str],
) -> None:
    """Book, per statement date, whatever the transactions don't explain as a market-value change.

    Expected ledger balance at a date = what the journal already holds through that date + everything this
    run appends dated on or before it (new transactions, the opening balance, earlier adjustments). The
    difference to the statement is posted against the valuation account so the balance assertion holds.
    """
    acct, cur = plan.account, plan.account.currency
    for point in points:
        vid = valuation_id(connector_id, acct.id, point.date)
        expected = ledger_balance(ledger, plan.ledger_account, cur, as_of=point.date)
        expected += sum((t.amount for t in plan.new_txns if t.posted <= point.date), Decimal("0"))
        if plan.opening is not None and plan.opening_date is not None and plan.opening_date <= point.date:
            expected += plan.opening
        expected += sum((d for when, d in plan.valuations if when <= point.date), Decimal("0"))
        delta = round_balance(point.balance - expected, cur)
        f = txn_file(connector_id, point.date)
        if vid in index:
            if delta != 0:  # booked earlier, and the statement was edited since
                warnings.append(
                    f"{acct.id}: balance for {point.date.isoformat()} changed since its valuation was booked "
                    f"(statement {money(point.balance, cur)}, ledger {money(expected, cur)}); "
                    "edit that valuation transaction or the balances file"
                )
            continue
        if delta != 0:
            block = format_transaction(
                point.date.isoformat(),
                f"Valuation adjustment: {acct.institution} {acct.name}",
                [(plan.ledger_account, money(delta, cur)), (plan.valuation_account or "", "")],
                tags={"ext_id": vid, "connector": connector_id},
                status="*",
            )
            appends_by_file.setdefault(f, []).append(block)
            plan.valuations.append((point.date, delta))
            imported.append((vid, f))
        # A statement that already matches leaves no trace: nothing to index, since the index must stay
        # rebuildable from the journal alone. It is simply re-checked (and still matches) on every run.


def format_txn(connector_id: str, ledger_account: str, t: ExternalTxn, currency: str = "USD") -> str:
    comments = []
    if t.memo:
        comments.append(f"memo: {t.memo}")
    if t.description and t.description.strip() != t.title:
        comments.append(f"desc: {t.description.strip()}")
    comments.extend(t.comments)
    postings = [(ledger_account, money(t.amount, currency)), (UNCLASSIFIED, "")]
    if t.memo_only:
        if t.amount or t.postings:
            raise ValueError("a memo-only entry carries no amount or postings")
        postings = []  # hledger accepts a transaction without postings: a dated, tagged note
    elif t.postings:
        wallet = t.postings[0].account
        if any(p.account == ledger_account and p.account != wallet for p in t.postings):
            raise ValueError("only account1 may post to the mapped wallet account")
        postings = balanced_postings(
            [
                {
                    "account": ledger_account
                    if p.account == wallet
                    else UNCLASSIFIED
                    if p.account in {"income:unknown", "expenses:unknown"}
                    else p.account,
                    "amount": format(p.amount, "f"),
                    "currency": p.currency or currency,
                }
                for p in t.postings
            ]
        )
    return format_transaction(
        t.posted.isoformat(),
        t.title,
        postings,
        tags={
            "ext_id": ext_id(connector_id, t.id),
            "connector": connector_id,
            **{k: v for k, v in t.tags.items() if k not in ("ext_id", "connector")},
        },
        status="*",
        comment_lines=comments,
    )


def render_assertions(connector_id: str, assertions: list[dict], run_id: int | None) -> str:
    """assertions: [{ledger_account, name, date, balance, currency}] — one per mapped account, latest balance."""
    lines = [
        f"; Balance assertions written by the {connector_id} connector. Regenerated on every sync — do not edit.",
        "",
    ]
    for a in sorted(assertions, key=lambda a: a["ledger_account"]):
        lines.append(
            format_transaction(
                a["date"],
                f"Balance check: {a['name']}",
                [
                    (
                        a["ledger_account"],
                        f"{money(Decimal('0'), a['currency'])} = {money(Decimal(a['balance']), a['currency'])}",
                    )
                ],
                tags={"connector": connector_id, **({"sync_run": str(run_id)} if run_id else {})},
                status="*",
            )
        )
    return "\n".join(lines) + ("\n" if lines[-1] else "")
