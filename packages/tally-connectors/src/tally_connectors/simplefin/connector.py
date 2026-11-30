"""SimpleFIN -> Snapshot."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar

from ..base import (
    Capability,
    ConnectorSetup,
    DateWindow,
    ExternalAccount,
    ExternalTxn,
    Holding,
    SetupField,
    Snapshot,
)
from ..registry import register
from .client import SimpleFinClient

MAX_WINDOW_DAYS = 90

# Where the operator re-authenticates a lapsed bank connection: the Bridge's own account page, the same for
# everyone (no per-institution or per-deployment URLs). Bridge error strings never carry a link of their own.
REAUTH_URL = "https://beta-bridge.simplefin.org/my-account"


@register
class SimpleFinConnector:
    kind: ClassVar[str] = "simplefin"
    capabilities: ClassVar[frozenset[Capability]] = frozenset(
        {Capability.TRANSACTIONS, Capability.BALANCES, Capability.HOLDINGS}
    )
    reauth_service: ClassVar[str] = "SimpleFIN Bridge"
    reauth_url: ClassVar[str] = REAUTH_URL
    setup: ClassVar[ConnectorSetup] = ConnectorSetup(
        title="SimpleFIN Bridge",
        blurb="Most US banks, cards and brokerages, through one app connection on the Bridge.",
        fields=(
            SetupField(
                "setup_token",
                "Setup token",
                placeholder="Paste the one-time setup token",
                help="On the Bridge, create an app connection and copy its setup token. It works once: tally "
                "exchanges it for a permanent access URL and keeps only that.",
            ),
        ),
    )

    @classmethod
    def prepare_setup(cls, values: dict, *, http: Any = None) -> tuple[str, dict]:
        """Exchange the one-time setup token for the access URL that becomes the stored secret."""
        return SimpleFinClient.claim(values["setup_token"], http=http), {}

    def __init__(
        self, connector_id: str, secret: str, config: dict | None = None, *, client: SimpleFinClient | None = None
    ):
        self.connector_id = connector_id
        self.client = client or SimpleFinClient(secret)
        self.config = config or {}

    def fetch(self, window: DateWindow | None = None, *, balances_only: bool = False) -> Snapshot:
        now = dt.datetime.now(dt.UTC)
        chunks = window.chunks(MAX_WINDOW_DAYS) if window and not balances_only else [window]
        merged: dict[str, ExternalAccount] = {}
        errors: list[str] = []
        requests = 0
        for w in chunks:
            raw = self.client.accounts(
                start=w.start if w else None, end=w.end if w else None, pending=True, balances_only=balances_only
            )
            requests += 1
            errors += [str(e) for e in raw.get("errors", [])]
            for acct in raw.get("accounts", []):
                parsed = parse_account(acct)
                if parsed.id in merged:
                    seen = {t.id for t in merged[parsed.id].transactions}
                    merged[parsed.id].transactions += [t for t in parsed.transactions if t.id not in seen]
                    merged[parsed.id].balance = parsed.balance
                    merged[parsed.id].balance_date = parsed.balance_date
                    merged[parsed.id].balance_date_reported = parsed.balance_date_reported
                else:
                    merged[parsed.id] = parsed
        return Snapshot(
            connector_id=self.connector_id,
            fetched_at=now,
            window=window,
            accounts=list(merged.values()),
            errors=errors,
            requests_used=requests,
        )


def parse_account(a: dict[str, Any]) -> ExternalAccount:
    org = a.get("org") or {}
    reported_date = _date(a.get("balance-date"))
    txns = [parse_txn(t) for t in a.get("transactions", [])]
    holdings = None
    if a.get("holdings") is not None:
        holdings = [parse_holding(h) for h in a["holdings"]]
    return ExternalAccount(
        id=str(a["id"]),
        institution=str(org.get("name") or org.get("domain") or "unknown"),
        name=str(a.get("name") or a["id"]),
        currency=str(a.get("currency") or "USD"),
        balance=_dec(a.get("balance")),
        available_balance=_dec(a["available-balance"]) if a.get("available-balance") not in (None, "") else None,
        balance_date=reported_date or dt.datetime.now(dt.UTC).date(),
        balance_date_reported=reported_date is not None,
        transactions=txns,
        holdings=holdings,
    )


def parse_txn(t: dict[str, Any]) -> ExternalTxn:
    posted_raw = t.get("posted") or 0
    transacted = _date(t.get("transacted_at"))
    pending = bool(t.get("pending")) or not posted_raw
    posted = _date(posted_raw) or transacted or dt.datetime.now(dt.UTC).date()
    if pending and transacted:
        posted = transacted
    return ExternalTxn(
        id=str(t["id"]),
        posted=posted,
        amount=_dec(t.get("amount")),
        payee=str(t.get("payee") or ""),
        description=str(t.get("description") or ""),
        memo=str(t.get("memo") or ""),
        pending=pending,
        transacted_at=transacted,
    )


def parse_holding(h: dict[str, Any]) -> Holding:
    return Holding(
        symbol=str(h.get("symbol") or h.get("description") or h.get("id") or "?"),
        description=str(h.get("description") or ""),
        quantity=_dec_or_none(h.get("shares")),
        market_value=_dec_or_none(h.get("market_value")),
        cost_basis=_dec_or_none(h.get("cost_basis")),
        currency=str(h.get("currency") or "USD"),
    )


def _dec(v: Any) -> Decimal:
    d = _dec_or_none(v)
    return d if d is not None else Decimal("0")


def _dec_or_none(v: Any) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        return Decimal(str(v))
    except InvalidOperation:
        return None


def _date(v: Any) -> dt.date | None:
    if v in (None, 0, "", "0"):
        return None
    try:
        return dt.datetime.fromtimestamp(int(v), tz=dt.UTC).date()
    except (TypeError, ValueError, OSError):
        return None
