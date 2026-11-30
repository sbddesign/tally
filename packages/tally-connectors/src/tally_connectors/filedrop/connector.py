"""Files dropped in a folder -> Snapshot.

For institutions no aggregator reaches (a workplace 401k, Venmo, an HSA):
the operator exports or transcribes statements into files and uploads them.

Layout of the connector's inbox directory (`config["dir"]`):

    <dir>/<external_account_id>/         one folder per account; the folder name is the external id
        *.csv                            transactions, read through hledger CSV rules
        <name>.csv.rules | csv.rules     per-file or per-folder rules (else tally's canonical rules)
        balances.csv                     `date,balance[,currency]` dated statement balances
        account.json                     optional {"name", "institution", "currency"}

Every fetch reads everything; the sync engine's ext_id index makes re-imports
no-ops, so `window` and `balances_only` are ignored (discovery must list the
folders and their balances either way). Any unreadable file aborts the fetch:
a partial first import would seed a wrong opening balance.
"""

from __future__ import annotations

import datetime as dt
from collections import Counter
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

from ..base import Capability, ConnectorError, DateWindow, ExternalAccount, Snapshot
from ..registry import register
from . import csvrules


@register
class FiledropConnector:
    kind: ClassVar[str] = "filedrop"
    capabilities: ClassVar[frozenset[Capability]] = frozenset({Capability.TRANSACTIONS, Capability.BALANCES})
    needs_secret: ClassVar[bool] = False
    setup: ClassVar[None] = None  # nothing to paste; manual accounts on Balances create these folders

    def __init__(self, connector_id: str, secret: str | None = None, config: dict | None = None):
        self.connector_id = connector_id
        self.config = config or {}
        if not self.config.get("dir"):
            raise ValueError("filedrop connector needs config['dir'] (the inbox directory)")
        self.dir = Path(str(self.config["dir"]))
        self.institution = str(self.config.get("institution") or "")

    def fetch(self, window: DateWindow | None = None, *, balances_only: bool = False) -> Snapshot:
        now = dt.datetime.now(dt.UTC)
        errors: list[str] = []
        accounts: list[ExternalAccount] = []
        requests = 0
        folders = (
            sorted(p for p in self.dir.iterdir() if p.is_dir() and not p.name.startswith("."))
            if self.dir.is_dir()
            else []
        )
        for folder in folders:
            acct, n = self._account(folder, errors, now.date())
            requests += n
            if acct is not None:
                accounts.append(acct)
        return Snapshot(
            connector_id=self.connector_id,
            fetched_at=now,
            window=window,
            accounts=accounts,
            errors=errors,
            requests_used=requests,
        )

    def _account(self, folder: Path, errors: list[str], today: dt.date) -> tuple[ExternalAccount | None, int]:
        ext = folder.name
        meta = read_meta(folder)
        csvs = sorted(p for p in folder.glob("*.csv") if p.name != csvrules.BALANCES_FILE)
        by_id = {}
        sources = {}
        file_rows: dict[str, list[Counter]] = {}
        shared_ids = set()
        zero_rows = []
        widest: dict[tuple[dt.date, Decimal], list[str]] = {}
        for p in csvs:
            rows = csvrules.run_hledger_print(p, csvrules.resolve_rules(p))
            # Suffixes distinguish repeated rows *within* one export. Overlapping exports must reuse
            # those ids, and the snapshot must contain each once (including its derived balance).
            collisions = []
            this_file: dict[str, Counter] = {}
            file_zeros = []
            same_value: dict[tuple[dt.date, Decimal], list[str]] = {}
            for position, txn in enumerate(csvrules.rows_to_txns(rows, ext, {}, file_zeros), start=1):
                this_file.setdefault(txn.base_id, Counter())[(txn.posted, txn.amount)] += 1
                same_value.setdefault((txn.posted, txn.amount), []).append(txn.id)
                if txn.id in by_id:
                    if by_id[txn.id].base_id != txn.base_id:
                        shared_ids.update((by_id[txn.id].base_id, txn.base_id))
                        if txn.id != txn.base_id:  # One file numbers this ID as a position, so it is one
                            by_id[txn.id].base_id = txn.base_id
                    source, original = sources[txn.id]
                    collisions.append(f"transaction {position} matches {source} transaction {original}")
                    by_id[txn.id].other_versions.append((txn.posted, txn.amount))
                else:
                    by_id[txn.id] = txn
                    sources[txn.id] = (p.name, position)
            for key, row_ids in same_value.items():
                if len(row_ids) > len(widest.get(key, ())):
                    widest[key] = row_ids
            for z in file_zeros:
                this_file.setdefault(z.base_id, Counter())[(z.posted, z.amount)] += 1
            zero_rows += file_zeros
            for base_id, counted in this_file.items():
                file_rows.setdefault(base_id, []).append(counted)
            if collisions:
                examples = "; ".join(collisions[:5])
                errors.append(
                    f"{ext}/{p.name}: {len(collisions)} cross-file matches imported once ({examples}). "
                    "These may be overlapping exports or separate identical purchases. Check against a statement; "
                    "map the bank's unique transaction reference to id/code when available. "
                    "Positions count nonzero imported transactions, not CSV line numbers."
                )
        # A zero row at an ID that has a real amount is one more file disagreeing about that ID.
        unread = {}
        for z in zero_rows:
            first = by_id.get(z.id) or unread.setdefault(z.id, z)
            if first.base_id != z.base_id:
                shared_ids.update((first.base_id, z.base_id))
                if z.id != z.base_id:
                    first.base_id = z.base_id
            first.other_versions.append((z.posted, z.amount))
        txns = list(by_id.values())
        txns.sort(key=lambda t: (t.posted, t.id))
        # Repeated codes are numbered by position, so the same rows can swap IDs between exports. That is only a swap
        # if every file holds exactly the same rows for the code; anything else may be a correction, so it warns.
        for t in [*txns, *unread.values()]:
            counts = file_rows[t.base_id]
            swapped = t.base_id not in shared_ids and all(c == counts[0] for c in counts)
            versions = [] if swapped else t.other_versions
            t.other_versions = list(dict.fromkeys(v for v in versions if v != (t.posted, t.amount)))

        currency = meta.get("currency", "").upper()
        history = []
        bal_file = folder / csvrules.BALANCES_FILE
        if bal_file.exists():
            for point, cur in csvrules.read_balances(bal_file):
                history.append(point)
                currency = currency or (cur or "")
        native = {t.postings[0].currency for t in txns if t.postings and t.postings[0].currency}
        if len(native) > 1 or (currency and native and native != {currency}):
            raise ConnectorError(f"{ext}: CSV wallet currency disagrees with account/statement currency")
        currency = currency or next(iter(native), "USD")
        if not history and not txns:
            # A declared account (account.json) with nothing to import yet is simply not there yet: the sync
            # engine must not see it, or it would record a zero opening balance before the first statement.
            if unread:
                errors.append(f"{ext}: every row is zero and there is no {csvrules.BALANCES_FILE}; skipped")
            elif not meta:
                errors.append(f"{ext}: folder has no transactions or balances; skipped")
            return None, len(csvs)
        if history:
            balance, balance_date = history[-1].balance, history[-1].date
        else:
            errors.append(f"{ext}: no {csvrules.BALANCES_FILE}; balance derived from the transactions")
            balance = sum((t.amount for t in txns), Decimal("0"))
            balance_date = max(t.posted for t in txns)
        return (
            ExternalAccount(
                id=ext,
                institution=meta.get("institution") or self.institution or "Files",
                name=meta.get("name") or ext,
                currency=currency or "USD",
                balance=balance,
                balance_date=balance_date,
                balance_from_rows=not history,
                transactions=txns,
                zero_rows=list(unread.values()),
                widest_file_rows=[(posted, amount, tuple(row_ids)) for (posted, amount), row_ids in widest.items()],
                balance_history=history,
            ),
            len(csvs),
        )


def read_meta(folder: Path) -> dict[str, str]:
    p = folder / csvrules.ACCOUNT_FILE
    return csvrules.read_account_json(p) if p.exists() else {}
