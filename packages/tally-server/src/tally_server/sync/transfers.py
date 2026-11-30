"""Pair a feed's transfers with the other side's bank row, by suggestion only (#176; reused by PayPal, #177).

A payment processor's payout leaves its balance for a clearing account ("on the way to the bank"); the bank feed
imports the deposit separately, against equity:unclassified. Filing that deposit to the clearing account closes
the pair, so no money is counted twice and no feed ever posts into another feed's account.

This module never edits the bank row: it belongs to another feed's import, and an import is only replaced on
explicit direction. It reads the journal (so it is stateless and survives restarts) and reports, as reviewable
feed caveats (#125), what a person or the agent should file with `categorize_transaction`:

- one unfiled bank row matches: file it to the clearing account;
- several rows, or several equal transfers in one window: ambiguous, nothing is suggested;
- the matching row is already filed to income or expenses: that counts the money twice;
- nothing matched a week after the expected date: the transfer is still in clearing.

A connector marks transfer entries with the tags `transfer` (shared by the transfer and anything that reverses it)
and `transfer_expected` (the date the other side should show it), and posts them between the feed account and the
clearing account.
"""

from __future__ import annotations

import datetime as dt
import re
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal

from tally_connectors.base import ConnectorWarning
from tally_core.ledger import Ledger
from tally_core.models import Transaction

from .journal_delta import UNCLASSIFIED, round_balance

BEFORE = dt.timedelta(days=1)  # a bank can show the money a day before the processor's arrival date
AFTER = dt.timedelta(days=4)  # ... or a few business days after
AGED = dt.timedelta(days=7)
RECENT = dt.timedelta(days=60)
CODES = ("transfer_match", "transfer_ambiguous", "transfer_double_count", "transfer_aged")


@dataclass
class _Transfer:
    transfer_id: str
    external_id: str
    clearing: str
    amount: Decimal  # posted to the clearing account
    commodity: str
    expected: dt.date
    closed: bool = False

    @property
    def window(self) -> tuple[dt.date, dt.date]:
        return self.expected - BEFORE, self.expected + AFTER


def _currency(commodity: str) -> str:
    return "USD" if commodity == "$" else commodity


def _amounts(t: Transaction, account: str) -> list[tuple[Decimal, str]]:
    return [
        (round_balance(Decimal(repr(a.quantity)), _currency(a.commodity)), a.commodity)
        for p in t.postings
        if p.account == account
        for a in p.amounts
    ]


def check(ledger: Ledger, connector_id: str, wallets: dict[str, str], today: dt.date) -> list[ConnectorWarning]:
    """`wallets`: ledger account -> external account id, for this feed's links in this book."""
    transfers: dict[str, _Transfer] = {}
    moves: dict[str, Decimal] = defaultdict(Decimal)  # transfer id -> net on the clearing account
    for t in ledger.transactions("tag:transfer"):
        if t.tags.get("connector") != connector_id:
            continue
        wallet = next((p.account for p in t.postings if p.account in wallets), None)
        others = [p.account for p in t.postings if p.account != wallet]
        if wallet is None or len(others) != 1:
            continue
        tid = t.tags["transfer"]
        for amount, commodity in _amounts(t, others[0]):
            moves[tid] += amount
            if t.tags.get("transfer_expected") and tid not in transfers:
                transfers[tid] = _Transfer(
                    tid,
                    wallets[wallet],
                    others[0],
                    amount,
                    commodity,
                    dt.date.fromisoformat(t.tags["transfer_expected"]),
                )
    open_ = [x for tid, x in transfers.items() if moves[tid] != 0]  # a failure or cancel nets it to zero
    if not open_:
        return []

    # 1. Already filed: a row from elsewhere took the clearing amount back out, on any date (a bank can be late).
    # Each such row closes one transfer of that amount, the nearest by date.
    counters: list[tuple[str, Decimal, str, dt.date]] = []
    for clearing in {x.clearing for x in open_}:
        for t in ledger.transactions(f"acct:^{re.escape(clearing)}$"):
            if t.tags.get("connector") == connector_id:
                continue
            for amount, commodity in _amounts(t, clearing):
                counters.append((clearing, amount, commodity, dt.date.fromisoformat(t.date)))
    # Every counter goes to its nearest open transfer of that amount: filing a later payout's row must not close
    # an earlier equal one and hide that one's own unfiled deposit.
    pairs = sorted(
        (abs((day - x.expected).days), x.expected, n, i)
        for n, x in enumerate(open_)
        for i, (clearing, amount, commodity, day) in enumerate(counters)
        if clearing == x.clearing and (amount, commodity) == (-x.amount, x.commodity)
    )
    taken: set[int] = set()
    for _, _, n, i in pairs:
        if i not in taken and not open_[n].closed:
            taken.add(i)
            open_[n].closed = True
    pending = [x for x in open_ if not x.closed]
    # Only recent transfers are searched for a bank row: an old unmatched one is reported as aged, and the scan
    # stays proportional to recent activity however long the feed has run.
    recent = [x for x in pending if x.expected >= today - RECENT]
    if not pending:
        return []
    rows: list[Transaction] = []
    if recent:
        start = min(x.window[0] for x in recent)
        end = max(x.window[1] for x in recent)
        rows = [
            t
            for t in ledger.transactions(f"date:{start.isoformat()}..{(end + dt.timedelta(days=1)).isoformat()}")
            if t.tags.get("connector") != connector_id
        ]

    # 2. Unfiled candidates: an asset row of the same amount, still in equity:unclassified.
    candidates: dict[str, list[Transaction]] = {}
    double: dict[str, list[Transaction]] = {}
    for x in recent:
        lo, hi = x.window
        for t in rows:
            if not lo <= dt.date.fromisoformat(t.date) <= hi:
                continue
            asset = next(
                (
                    p.account
                    for p in t.postings
                    if p.account.startswith("assets:")
                    and p.account not in (x.clearing, *wallets)
                    and (x.amount, x.commodity) in _amounts(t, p.account)
                ),
                None,
            )
            if asset is None:
                continue
            if (-x.amount, x.commodity) in _amounts(t, UNCLASSIFIED):
                candidates.setdefault(x.transfer_id, []).append(t)
            elif any(
                p.account.split(":", 1)[0] in ("income", "revenue", "expenses")
                and (-x.amount, x.commodity) in _amounts(t, p.account)
                for p in t.postings
            ):
                double.setdefault(x.transfer_id, []).append(t)
    claims: dict[int, int] = defaultdict(int)
    for rows_ in candidates.values():
        for t in rows_:
            claims[id(t)] += 1
    filed_claims: dict[int, int] = defaultdict(int)
    for rows_ in double.values():
        for t in rows_:
            filed_claims[id(t)] += 1

    out = []
    for x in pending:
        money = f"{x.amount:,} {_currency(x.commodity)}"
        found = candidates.get(x.transfer_id, [])
        if len(found) == 1 and claims[id(found[0])] == 1:
            t = found[0]
            account = next(p.account for p in t.postings if p.account.startswith("assets:"))
            out.append(
                _warning(
                    "transfer_match",
                    "Transfers to file",
                    "Each transfer below has one matching bank row. File that row's equity:unclassified posting to "
                    "the clearing account (categorize_transaction) so the money is not counted twice.",
                    x,
                    f"{x.transfer_id} {money} = {account} {t.date} {t.description}",
                )
            )
        elif found:
            out.append(
                _warning(
                    "transfer_ambiguous",
                    "Transfers with more than one possible bank row",
                    "Several bank rows, or several equal transfers, fit the same dates and amount, so none is "
                    "suggested. Check the processor's payout details and file the right row to the clearing account.",
                    x,
                    f"{x.transfer_id} {money}: {len(found)} candidate rows",
                )
            )
        elif len(double.get(x.transfer_id, [])) == 1 and filed_claims[id(double[x.transfer_id][0])] == 1:
            # Only one filed row fits and nothing else claims it; still worded as a check, since an unrelated
            # payment of the same amount can be real income while the deposit has not synced yet.
            t = double[x.transfer_id][0]
            out.append(
                _warning(
                    "transfer_double_count",
                    "Transfers that may be filed as income or expense",
                    "Each transfer below has no unfiled bank row, but one row of the same amount and dates is filed "
                    "to income or expenses. If that row is this transfer's deposit, the processor feed already books "
                    "the sales behind it: refile it to the clearing account. If it is unrelated, leave it.",
                    x,
                    f"{x.transfer_id} {money} = {t.date} {t.description}",
                )
            )
        elif today > x.expected + AGED:
            out.append(
                _warning(
                    "transfer_aged",
                    "Transfers still on the way",
                    "These transfers were due more than a week ago and no bank row was filed to the clearing "
                    "account. Find the bank row (matching only looks in the same book as this feed) and file it "
                    "there, or check with the processor whether the payout failed.",
                    x,
                    f"{x.transfer_id} {money} due {x.expected.isoformat()}",
                )
            )
    return out


def _warning(code: str, title: str, message: str, x: _Transfer, item: str) -> ConnectorWarning:
    return ConnectorWarning(
        code=code, title=title, message=message, item_id=item, external_account_id=x.external_id, date=x.expected
    )
