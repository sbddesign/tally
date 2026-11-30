"""Connector-agnostic data shapes and the Connector protocol."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum
from typing import ClassVar, Protocol, runtime_checkable

from pydantic import BaseModel, Field, model_validator


class Capability(StrEnum):
    TRANSACTIONS = "transactions"
    BALANCES = "balances"
    HOLDINGS = "holdings"


class ConnectorError(Exception):
    """A fetch failed (network, auth, rate limit...). Message is user-facing."""


class RateLimited(ConnectorError):
    pass


class Forbidden(ConnectorError):
    pass


# Aggregators report a lapsed bank login as free text ("Auth required for ...", "Reauth required"). Sync keeps
# those strings as run warnings/errors; this is the one place that decides whether such a string means the
# operator has to go re-authenticate somewhere, so the UI can offer the way there.
_REAUTH = re.compile(
    r"\bre-?auth(?:enticat|oriz)?\w*\b"  # reauth, re-auth, reauthenticate, re-authorization...
    r"|\b(?:auth(?:entication|orization)?|login|log-in|credentials?|mfa)\s+(?:is\s+)?(?:required|needed|expired)\b"
    r"|\bauthentication\s+(?:has\s+)?(?:failed|expired)\b",
    re.IGNORECASE,
)


def needs_reauth(message: str | None) -> bool:
    """True when a connector error/warning says the institution login must be redone by a person."""
    return bool(message) and _REAUTH.search(message) is not None


# What a person has to paste to connect a kind of feed from the browser. A connector class that can be set up
# this way declares `setup: ClassVar[ConnectorSetup]` and a classmethod `prepare_setup(values, *, http=None)`
# returning `(secret, config)`, doing whatever network step turns the pasted values into the stored secret (a
# SimpleFIN setup token is exchanged for the access URL; a Strike key is checked with one request). Kinds whose
# setup needs the server's CLI (bitcoin: a Core rescan that blocks for hours) declare `setup = None`. These stay
# off the `Connector` protocol on purpose: it is runtime-checkable, and not every kind has them.
@dataclass(frozen=True)
class SetupField:
    name: str
    label: str
    secret: bool = True  # rendered as a password input and never echoed back
    placeholder: str = ""
    help: str = ""


@dataclass(frozen=True)
class ConnectorSetup:
    title: str
    blurb: str
    fields: tuple[SetupField, ...]


class DateWindow(BaseModel):
    start: dt.date
    end: dt.date  # inclusive

    def chunks(self, max_days: int) -> list[DateWindow]:
        out = []
        s = self.start
        while s <= self.end:
            e = min(self.end, s + dt.timedelta(days=max_days - 1))
            out.append(DateWindow(start=s, end=e))
            s = e + dt.timedelta(days=1)
        return out


class ExternalPosting(BaseModel):
    account: str
    amount: Decimal
    currency: str = ""  # blank inherits the external account's currency


class ExternalTxn(BaseModel):
    id: str
    posted: dt.date
    amount: Decimal  # sign as in hledger: negative = money leaves the account
    payee: str = ""
    description: str = ""
    memo: str = ""
    pending: bool = False
    transacted_at: dt.date | None = None
    postings: list[ExternalPosting] = Field(default_factory=list)  # first account is the mapped wallet
    # Extra journal tags: identifiers only (hledger ends a tag value at a comma or newline; free text belongs in
    # payee/memo). `ext_id` and `connector` are the import identity and cannot be overridden here.
    tags: dict[str, str] = Field(default_factory=dict)
    # A note with no postings (amount 0), e.g. what a Stripe payout contained; `comments` are its body lines.
    memo_only: bool = False
    comments: list[str] = Field(default_factory=list)
    # Dates and amounts another source file gives for this ID. This row is the one imported; the others only warn.
    other_versions: list[tuple[dt.date, Decimal]] = Field(default_factory=list)
    # The ID before any position suffix. Rows that repeat a code share it; a bank's own TX-5 does not join TX.
    base_id: str = ""

    @property
    def title(self) -> str:
        return (self.payee or self.description or "(no description)").strip()


class Holding(BaseModel):
    symbol: str
    description: str = ""
    quantity: Decimal | None = None
    market_value: Decimal | None = None
    cost_basis: Decimal | None = None
    currency: str = "USD"


class BalancePoint(BaseModel):
    """A dated statement balance. Connectors that only know the current balance leave the history empty."""

    date: dt.date
    balance: Decimal


class ChainTip(BaseModel):
    """Where a Bitcoin node stood when it answered a refresh. A successful RPC says nothing about this."""

    chain: str
    height: int
    headers: int  # the most-work header the node has seen, from its peers; can run ahead of `height`
    block_time: dt.datetime | None = None  # None when the node would not say
    checked_at: dt.datetime


class ExternalAccount(BaseModel):
    id: str
    institution: str
    name: str
    currency: str = "USD"
    balance: Decimal
    available_balance: Decimal | None = None
    balance_date: dt.date
    balance_date_reported: bool = True  # False when a connector substitutes the refresh date
    balance_reported: bool = True  # False when the source gave no balance, so `balance` is only a placeholder
    balance_from_rows: bool = False  # True when the balance is only the sum of these rows, so it can't explain them
    transactions: list[ExternalTxn] = Field(default_factory=list)
    # All-zero rows no file gave a real amount for. Never imported; only a known ID corrected to zero is reported.
    zero_rows: list[ExternalTxn] = Field(default_factory=list)
    # For each date and amount, the row IDs of the file holding the most such rows. More than that in the book means
    # the rows came in under more than one set of IDs (#240). Only file feeds, whose IDs can change, set this.
    widest_file_rows: list[tuple[dt.date, Decimal, tuple[str, ...]]] = Field(default_factory=list)
    holdings: list[Holding] | None = None
    balance_history: list[BalancePoint] = Field(default_factory=list)  # ascending by date; may include `balance`
    # Where the first sync's opening balance is booked. A processor balance holds sales not yet paid out, which
    # belong in income, so it opens against equity:unclassified for the agent to file. None = opening balances.
    opening_account: str | None = None
    chain_tip: ChainTip | None = None

    @model_validator(mode="after")
    def _no_balance_has_no_date(self) -> ExternalAccount:
        if not self.balance_reported:
            self.balance_date_reported = False
        return self

    def summary(self) -> dict:
        """JSON-safe summary without the transaction list (what the UI shows for unmapped accounts)."""
        extra = {"chain_tip": self.chain_tip.model_dump(mode="json")} if self.chain_tip else {}
        return {
            "id": self.id,
            "institution": self.institution,
            "name": self.name,
            "currency": self.currency,
            "balance": str(self.balance) if self.balance_reported else None,
            "available_balance": None if self.available_balance is None else str(self.available_balance),
            "balance_date": self.balance_date.isoformat(),
            "transaction_count": len(self.transactions),
            "pending_count": sum(1 for t in self.transactions if t.pending),
            "holdings_count": None if self.holdings is None else len(self.holdings),
            "balance_points": len(self.balance_history),
            **extra,
        }


class ConnectorWarning(BaseModel):
    title: str = "Feed caveat"
    docs_url: str | None = None
    code: str
    message: str
    item_id: str
    external_account_id: str | None = None
    date: dt.date | None = None


class Snapshot(BaseModel):
    connector_id: str
    fetched_at: dt.datetime
    window: DateWindow | None = None
    accounts: list[ExternalAccount] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    warnings: list[ConnectorWarning] = Field(default_factory=list)
    requests_used: int = 1


@runtime_checkable
class Connector(Protocol):
    kind: ClassVar[str]
    capabilities: ClassVar[frozenset[Capability]]
    connector_id: str

    def fetch(self, window: DateWindow | None = None, *, balances_only: bool = False) -> Snapshot: ...
