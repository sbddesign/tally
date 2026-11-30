"""Read-side wrapper around the hledger CLI.

`Ledger` answers questions (balances, transactions, prices) by shelling out to
`hledger`. Writes go through `JournalWriter` so that locking, validation and
rollback live in one place.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import os
import shutil
import subprocess
from pathlib import Path

from . import layout
from .journal_lock import journal_lock
from .models import BASE_COMMODITY, Amount, LedgerError, Posting, Transaction, parse_amount, parse_amounts
from .periods import resolve_period


class Ledger:
    def __init__(
        self, journal: str | os.PathLike, today: dt.date | None = None, *, strict_accounts: bool | None = None
    ):
        self.journal = Path(journal)
        self._today = today  # None = the real current date, evaluated per call
        if shutil.which("hledger") is None:
            raise LedgerError("hledger is not installed or not on PATH")
        # In the multi-file layout we declare accounts, so `check accounts` is meaningful.
        # Strict account checking only makes sense in the multi-file layout, where accounts.journal is declared.
        self.strict_accounts = (
            strict_accounts
            if strict_accounts is not None
            else (self.multi_file and (self.journal.parent / layout.ACCOUNTS).exists())
        )

    @property
    def today(self) -> dt.date:
        return self._today or dt.date.today()

    @today.setter
    def today(self, value: dt.date | None) -> None:
        self._today = value

    @property
    def journal_dir(self) -> Path:
        return self.journal.parent

    @property
    def multi_file(self) -> bool:
        return layout.is_multi_file(self.journal)

    # ------------------------------------------------------------------ core
    def run(self, *args: str, allow_missing: bool = True, ignore_assertions: bool = True) -> str:
        """Run an hledger command. Reads ignore balance assertions (`-I`): they are enforced at write
        time by `check()` via the writer, and a stale assertion must never make the books unreadable."""
        with journal_lock(self.journal_dir, allow_unlocked=True):
            if not self.journal.exists():
                if allow_missing:
                    return ""
                raise LedgerError(f"journal not found: {self.journal}")
            cmd = [
                "hledger",
                "-f",
                str(self.journal),
                "--infer-market-prices",
                *(["-I"] if ignore_assertions else []),
                *args,
            ]
            proc = subprocess.run(cmd, capture_output=True, text=True)
            if proc.returncode != 0:
                raise LedgerError(proc.stderr.strip() or f"hledger failed: {' '.join(cmd)}")
            return proc.stdout

    def _csv(self, *args: str) -> list[dict[str, str]]:
        out = self.run(*args, "-O", "csv")
        if not out.strip():
            return []
        return list(csv.DictReader(io.StringIO(out)))

    def check(self, *extra: str, assertions: bool = True) -> None:
        """Run hledger's checks: parse + balanced + assertions, plus declared accounts when strict.

        `assertions=False` skips balance assertions; everything else is still checked.
        """
        checks = ["assertions"] if assertions else []
        if self.strict_accounts:
            checks.append("accounts")
        self.run("check", *checks, *extra, allow_missing=False, ignore_assertions=not assertions)

    # -------------------------------------------------------------- balances
    def balances(
        self,
        query: str = "",
        *,
        period: str | None = None,
        in_base: bool = False,
        depth: int | None = None,
        flat: bool = True,
        end: str | None = None,
        empty: bool = False,
    ) -> list[tuple[str, list[Amount]]]:
        """Account balances for a query. Returns [(account, [amounts])].

        `empty=True` also lists accounts holding nothing: a declared account with no postings gets an
        empty amount list, and an account whose postings net to zero gets a zero amount in its commodity
        (so a drained bitcoin account still reads as BTC). A declared account that was never posted to and
        sits above another row (`assets` over `assets:bank:checking`) only groups its descendants and is
        left out; a parent with postings of its own is a holding and stays, even at zero.
        """
        # The bare layout gives one row per (account, commodity), so a zero balance keeps its commodity
        # instead of collapsing to a plain "0" like the default layout does.
        args = ["balance", "-N", "--layout=bare"]
        if flat:
            args.append("--flat")
        if query:
            args += query.split()
        if period:
            args += ["-p", period]
        if end:
            args += ["-e", end]
        if in_base:
            args += ["-X", BASE_COMMODITY]
        if depth is not None:
            args += ["--depth", str(depth)]
        if empty:
            args += ["--empty", "--declared"]
        rows: dict[str, list[Amount]] = {}
        for r in self._csv(*args):
            amts = rows.setdefault(r["account"], [])
            if r["commodity"]:  # blank commodity = a declared account with no postings at all
                amts.append(Amount(float(r["balance"].replace(",", "")), r["commodity"]))
        if empty:
            # No amounts at all means hledger saw no postings: such a row above another row is grouping only.
            rows = {
                acct: amts
                for acct, amts in rows.items()
                if amts or not any(other.startswith(acct + ":") for other in rows)
            }
        return list(rows.items())

    def total(self, query: str, *, period: str | None = None, in_base: bool = True, end: str | None = None) -> float:
        """Total of a query in base currency (sums the parsed balances)."""
        rows = self.balances(query, period=period, in_base=in_base, end=end)
        return round(sum(a.quantity for _, amts in rows for a in amts if a.commodity == BASE_COMMODITY), 2)

    def commodity_total(self, query: str, commodity: str) -> float:
        rows = self.balances(query, in_base=False)
        return sum(a.quantity for _, amts in rows for a in amts if a.commodity == commodity)

    def monthly_totals(self, query: str, period: str, *, depth: int = 1) -> list[tuple[str, float]]:
        """[(YYYY-MM, total in base currency)] for a query over a period; quiet months are 0."""
        rows = self._csv(
            "balance", *query.split(), "-M", "-p", period, "--depth", str(depth), "-N", "-X", BASE_COMMODITY
        )
        if not rows:
            return []
        months = [k for k in rows[0].keys() if k != "account"]
        out = []
        for m in months:
            total = sum(a.quantity for r in rows for a in parse_amounts(r.get(m, "0")))
            out.append((m, round(total, 2)))
        return out

    def account_names(self, *, declared_only: bool = False) -> list[str]:
        out = self.run("accounts", *(["--declared"] if declared_only else []))
        return [line.strip() for line in out.splitlines() if line.strip()]

    # ---------------------------------------------------------- transactions
    def transactions(self, query: str = "", *, period: str | None = None) -> list[Transaction]:
        args = ["print", "-O", "json"]
        if query:
            args += query.split()
        if period:
            args += ["-p", period]
        out = self.run(*args)
        if not out.strip():
            return []
        data = json.loads(out)
        txns = []
        for t in data:
            postings = []
            for p in t["tpostings"]:
                amts = [Amount(float(a["aquantity"]["floatingPoint"]), a["acommodity"]) for a in p["pamount"]]
                assertion = p.get("pbalanceassertion")
                expected = assertion["baamount"] if assertion else None
                postings.append(
                    Posting(
                        p["paccount"],
                        amts,
                        Amount(float(expected["aquantity"]["floatingPoint"]), expected["acommodity"])
                        if expected
                        else None,
                        bool(assertion and assertion.get("batotal")),
                        bool(assertion and assertion.get("bainclusive")),
                    )
                )
            tags = dict(t.get("ttags", []))
            status = {"Cleared": "*", "Pending": "!"}.get(t.get("tstatus", ""), "")
            txns.append(
                Transaction(int(t["tindex"]), t["tdate"], t["tdescription"], postings, tags=tags, status=status)
            )
        return txns

    def latest_price(self, commodity: str) -> float | None:
        entry = self.latest_price_entry(commodity)
        return entry[1] if entry else None

    def latest_price_entry(self, commodity: str) -> tuple[str, float] | None:
        """(date, USD price) of the latest usable quote, including inferred market prices."""
        return self.price_entries().get(commodity)

    def price_entries(self) -> dict[str, tuple[str, float]]:
        """Latest usable USD quote per commodity, read together in one command."""
        found = {}
        for line in self.run("prices").splitlines():
            parts = line.split()
            # P DATE [TIME] COMMODITY PRICE
            if len(parts) >= 5 and ":" in parts[2]:
                parts.pop(2)
            if len(parts) >= 4 and parts[0] == "P":
                try:
                    amount = parse_amount(" ".join(parts[3:]))
                    if amount.commodity == BASE_COMMODITY and amount.quantity > 0:
                        found[parts[2]] = (parts[1], amount.quantity)
                except LedgerError:
                    continue
        return found

    # -------------------------------------------------------------- periods
    def resolve_period(self, period: str | None) -> str | None:
        return resolve_period(period, self.today)
