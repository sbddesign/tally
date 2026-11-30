"""Plain data types shared by the ledger wrapper, tools and the HTTP API."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

BASE_COMMODITY = "$"
BTC = "BTC"


class LedgerError(Exception):
    """Raised when hledger fails or the journal is unusable."""


@dataclass
class Amount:
    quantity: float
    commodity: str

    def __str__(self) -> str:
        return fmt_amount(self.quantity, self.commodity)

    def to_dict(self) -> dict:
        return {"quantity": self.quantity, "commodity": self.commodity, "text": str(self)}


@dataclass
class Posting:
    account: str
    amounts: list[Amount] = field(default_factory=list)
    balance_assertion: Amount | None = None
    assertion_total: bool = False
    assertion_inclusive: bool = False

    @property
    def assertion_text(self) -> str:
        if self.balance_assertion is None:
            return ""
        marker = "==" if self.assertion_total else "="
        return f"{marker}{'*' if self.assertion_inclusive else ''} {self.balance_assertion}"

    def to_dict(self) -> dict:
        return {
            "account": self.account,
            "amount": ", ".join(str(a) for a in self.amounts),
            "amounts": [a.to_dict() for a in self.amounts],
            **(
                {"balance_assertion": self.balance_assertion.to_dict(), "assertion": self.assertion_text}
                if self.balance_assertion is not None
                else {}
            ),
        }


@dataclass
class Transaction:
    index: int
    date: str
    description: str
    postings: list[Posting]
    tags: dict[str, str] = field(default_factory=dict)
    status: str = ""

    @property
    def is_balance_check(self) -> bool:
        return any(p.balance_assertion is not None for p in self.postings) and all(
            a.quantity == 0 for p in self.postings for a in p.amounts
        )

    def to_dict(self) -> dict:
        return {
            "id": self.index,
            "date": self.date,
            "description": self.description,
            "status": self.status,
            "tags": self.tags,
            "postings": [p.to_dict() for p in self.postings],
        }


def fmt_amount(q: float, commodity: str) -> str:
    if commodity == BASE_COMMODITY:
        sign = "-" if q < 0 else ""
        return f"{sign}${abs(q):,.2f}"
    if commodity.upper() == BTC:
        return f"{q:.8f} BTC"
    return f"{q:,.2f} {commodity}"


_AMT_RE = re.compile(r"^\s*(-?)\$?\s*(-?[\d,]*\.?\d+)\s*([A-Za-z\"][^\s]*)?\s*$")


def parse_amount(text: str) -> Amount:
    """Parse an hledger-printed amount like '$1,234.50', '-$5.00', '0.5 BTC'."""
    text = text.strip()
    if not text or text == "0":
        return Amount(0.0, BASE_COMMODITY)
    m = _AMT_RE.match(text)
    if not m:
        raise LedgerError(f"cannot parse amount: {text!r}")
    neg, num, comm = m.groups()
    q = float(num.replace(",", ""))
    if neg == "-":
        q = -q
    commodity = comm.strip('"') if comm else BASE_COMMODITY
    if "$" not in text and not comm:
        commodity = ""
    return Amount(q, commodity)


def parse_amounts(cell: str) -> list[Amount]:
    """A CSV balance cell may hold several commodities separated by ', '."""
    cell = cell.strip()
    if not cell or cell == "0":
        return []
    return [parse_amount(part) for part in cell.split(", ")]
