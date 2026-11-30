"""Strike -> Snapshot.

Strike keeps one balance per currency, so the connector exposes one external
account per currency (ids "usd", "btc", ...). History comes from the endpoints
that can list it (deposits, payouts, receives, invoices) plus the events feed,
which is the only way to discover outgoing payments and currency-exchange
quotes (bitcoin buys/sells). History outside the available event window cannot
be discovered this way and may be folded into the initial opening balance.
A balanced account does not establish complete history; payout coverage and the
event retention window are not established by the public collection references. Strike's list endpoints have no date filters; every fetch is
a full fetch and the sync engine's ext_id index makes re-imports no-ops, so
`window` is ignored.

Events are also the settlement-date source for records that carry no usable
timestamp of their own: deposits (no date fields at all) and paid invoices
(`created` is issuance, not settlement). A settled deposit with no date from
either source is *skipped* — never guessed onto the sync date, which would
book it in the wrong period — and left for the opening balance to absorb;
that skip is stable across syncs because the record stays dateless.

Every fetch error is fatal: a missing scope or a transient failure on any
history endpoint aborts the run instead of degrading to partial history,
because a partial first sync would seed an opening balance that double-counts
the missing transactions once they appear on a later, complete sync.

A currency exchange touches two balances, so it becomes two transactions
(ids "exchange:<id>:src" / ":tgt"), each counter-posted to equity:unclassified
like every other import.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal, InvalidOperation
from typing import Any, ClassVar

from ..base import (
    Capability,
    ConnectorError,
    ConnectorSetup,
    ConnectorWarning,
    DateWindow,
    ExternalAccount,
    ExternalTxn,
    Forbidden,
    SetupField,
    Snapshot,
)
from ..registry import register
from .client import DEFAULT_BASE_URL, StrikeClient

ACCOUNT_NAMES = {"USD": "Cash (USD)", "BTC": "Bitcoin"}
PAYMENT_EVENT_PREFIX = "payment."
EXCHANGE_EVENT_PREFIX = "currency-exchange-quote."


@register
class StrikeConnector:
    kind: ClassVar[str] = "strike"
    capabilities: ClassVar[frozenset[Capability]] = frozenset({Capability.TRANSACTIONS, Capability.BALANCES})
    setup: ClassVar[ConnectorSetup] = ConnectorSetup(
        title="Strike",
        blurb="USD and bitcoin balances with API-visible activity. Older history may need statement backfill.",
        fields=(
            SetupField(
                "api_key",
                "API key",
                placeholder="Paste an API key from the Strike dashboard",
                help="Make it in the Strike dashboard under API keys with the read scopes for balances, deposits, "
                "payouts, receives, invoices, payments, currency exchanges and events.",
            ),
        ),
    )

    @classmethod
    def prepare_setup(cls, values: dict, *, http: Any = None) -> tuple[str, dict]:
        """Check the key with the cheapest authenticated call before it is stored."""
        key = (values.get("api_key") or "").strip()
        try:
            StrikeClient(key, http=http).balances()
        except Forbidden as e:
            raise ConnectorError("Strike rejected that API key: check that it is valid and has the read scopes") from e
        return key, {}

    def __init__(
        self, connector_id: str, secret: str, config: dict | None = None, *, client: StrikeClient | None = None
    ):
        self.connector_id = connector_id
        self.config = config or {}
        self.client = client or StrikeClient(secret, base_url=str(self.config.get("base_url") or DEFAULT_BASE_URL))

    def fetch(self, window: DateWindow | None = None, *, balances_only: bool = False) -> Snapshot:
        now = dt.datetime.now(dt.UTC)
        today = now.date()
        before = self.client.requests
        warnings: list[ConnectorWarning] = []
        accounts = {a.currency: a for a in (parse_balance(b, today) for b in self.client.balances())}
        if not balances_only:
            for currency, txn in self._transactions(today, warnings):
                acct = accounts.get(currency)
                if acct is None:
                    # Strike doesn't say what leaving a currency out of /v1/balances means, so it isn't a zero.
                    acct = ExternalAccount(
                        id=currency.lower(),
                        institution="Strike",
                        name=account_name(currency),
                        currency=currency,
                        balance=Decimal("0"),
                        balance_date=today,
                        balance_reported=False,
                    )
                    accounts[currency] = acct
                acct.transactions.append(txn)
            for acct in accounts.values():
                acct.transactions.sort(key=lambda t: (t.posted, t.id))
        return Snapshot(
            connector_id=self.connector_id,
            fetched_at=now,
            window=window,
            accounts=list(accounts.values()),
            warnings=warnings,
            requests_used=self.client.requests - before,
        )

    def _transactions(self, today: dt.date, warnings: list[ConnectorWarning]) -> list[tuple[str, ExternalTxn]]:
        # Events come first: they enumerate payments/exchanges and date deposits/invoices.
        # No error is caught anywhere here — see the module docstring.
        payment_ids: dict[str, None] = {}  # insertion-ordered sets
        exchange_ids: dict[str, None] = {}
        event_dates: dict[str, dt.date] = {}  # entityId -> latest event date (~settlement)
        for ev in self.client.events():
            etype = str(ev.get("eventType") or "")
            entity = str((ev.get("data") or {}).get("entityId") or "")
            when = _date(ev.get("created"))
            if not entity:
                continue
            if when and (entity not in event_dates or when > event_dates[entity]):
                event_dates[entity] = when
            if etype.startswith(PAYMENT_EVENT_PREFIX):
                payment_ids[entity] = None
            elif etype.startswith(EXCHANGE_EVENT_PREFIX):
                exchange_ids[entity] = None
        out: list[tuple[str, ExternalTxn]] = []
        for d in self.client.deposits():
            out += deposit_txns(d, event_dates, warnings, today)
        payouts = self.client.payouts()
        if not payouts:
            warnings.append(
                ConnectorWarning(
                    code="strike_payout_coverage",
                    title="Payout history coverage",
                    docs_url="https://docs.strike.me/api/get-payouts/",
                    item_id="payouts",
                    message="Strike returned no payouts; bank-withdrawal history coverage is unverified. "
                    "Compare the Strike statement before treating the opening balance as complete history.",
                )
            )
        for p in payouts:
            out += payout_txns(p, today)
        for r in self.client.receives():
            out += receive_txns(r, today)
        for i in self.client.invoices():
            out += invoice_txns(i, event_dates)
        for pid in payment_ids:
            out += payment_txns(self.client.payment(pid), today)
        for qid in exchange_ids:
            out += exchange_txns(self.client.exchange_quote(qid), today)
        return out


def account_name(currency: str) -> str:
    return ACCOUNT_NAMES.get(currency, f"Cash ({currency})")


def parse_balance(b: dict[str, Any], as_of: dt.date) -> ExternalAccount:
    cur = str(b.get("currency") or "USD").upper()
    # Owned funds = available + outgoing + reserved; reserved money is still ours.
    # Strike's `total` field omits reservations, and `pending` (unsettled
    # deposits) is excluded to match a ledger that only posts settled txns.
    balance = _dec(b.get("available")) + _dec(b.get("outgoing")) + _dec(b.get("reserved"))
    return ExternalAccount(
        id=cur.lower(),
        institution="Strike",
        name=account_name(cur),
        currency=cur,
        balance=balance,
        available_balance=_dec_or_none(b.get("available")),
        balance_date=as_of,
    )


def deposit_txns(
    d: dict[str, Any], event_dates: dict[str, dt.date], warnings: list[ConnectorWarning], fallback: dt.date
) -> list[tuple[str, ExternalTxn]]:
    state = str(d.get("state") or "").upper()
    if state == "FAILED":
        return []
    amount, cur = _money(d.get("amount"))
    if amount is None:
        return []
    pending = state in ("NEW", "PENDING")
    # Live deposit records carry no date fields; the deposit.updated event is
    # the settlement date. A settled deposit with neither (older than the
    # available events feed) is skipped rather than mis-dated into the current
    # period — the opening balance absorbs it, stably, on every sync.
    posted = _date(d.get("completed") or d.get("created")) or event_dates.get(str(d.get("id")))
    if posted is None:
        if not pending:
            warnings.append(
                ConnectorWarning(
                    code="strike_deposit_date_missing",
                    title="Deposits without settlement dates",
                    docs_url="https://docs.strike.me/api/get-deposits/",
                    item_id=str(d.get("id")),
                    external_account_id=cur.lower(),
                    message="Settled deposits have no settlement date available and are folded into the opening balance. "
                    "Recover dated history with native IDs and reconcile the opening balance before importing.",
                )
            )
            return []
        posted = fallback
    memo_bits = []
    fee, _ = _money(d.get("fee"))
    total, _ = _money(d.get("totalAmount"))
    if fee:
        memo_bits.append(f"fee {fee} of {total or amount} pulled from bank")
    txn = ExternalTxn(
        id=f"deposit:{d.get('id')}",
        posted=posted,
        amount=amount,
        payee="Bank deposit",
        memo="; ".join(memo_bits),
        pending=pending,
    )
    out = [(cur, txn)]
    if state == "REVERSED":
        out.append(
            (
                cur,
                ExternalTxn(
                    id=f"deposit:{d.get('id')}:reversal", posted=posted, amount=-amount, payee="Bank deposit reversed"
                ),
            )
        )
    return out


def payout_txns(p: dict[str, Any], fallback: dt.date) -> list[tuple[str, ExternalTxn]]:
    state = str(p.get("state") or "").upper()
    if state == "FAILED":
        return []
    amount, cur = _money(p.get("amount"))
    if amount is None:
        return []
    fee, fee_cur = _money(p.get("fee"))
    # Live payouts nest the policy as fee.feePolicy; accept the top level too.
    fee_obj = p.get("fee") if isinstance(p.get("fee"), dict) else {}
    policy = str(fee_obj.get("feePolicy") or p.get("feePolicy") or "").upper()
    total = amount + fee if fee and policy == "EXCLUSIVE" and fee_cur == cur else amount
    posted = _date(p.get("completed") or p.get("initiated") or p.get("created")) or fallback
    memo_bits = []
    if p.get("reference"):
        memo_bits.append(f"ref {p['reference']}")
    if fee:
        memo_bits.append(f"fee {fee} ({policy.lower() or 'unknown policy'})")
    txn = ExternalTxn(
        id=f"payout:{p.get('id')}",
        posted=posted,
        amount=-total,
        payee="Bank withdrawal",
        memo="; ".join(memo_bits),
        pending=state in ("NEW", "INITIATED"),
    )
    out = [(cur, txn)]
    if state == "REVERSED":
        out.append(
            (
                cur,
                ExternalTxn(
                    id=f"payout:{p.get('id')}:reversal", posted=posted, amount=total, payee="Bank withdrawal reversed"
                ),
            )
        )
    return out


def receive_txns(r: dict[str, Any], fallback: dt.date) -> list[tuple[str, ExternalTxn]]:
    amount, cur = _money(r.get("amountCredited"))
    if amount is None:
        return []
    rtype = str(r.get("type") or "").upper()
    payee = {"LIGHTNING": "Lightning receive", "ONCHAIN": "Onchain receive", "P2P": "P2P receive"}.get(rtype, "Receive")
    memo_bits = []
    received, received_cur = _money(r.get("amountReceived"))
    if received is not None and received_cur != cur:
        memo_bits.append(f"received {received} {received_cur}, credited as {cur}")
    txid = (r.get("onchain") or {}).get("transactionId")
    if txid:
        memo_bits.append(f"txid {txid}")
    desc = str((r.get("lightning") or {}).get("description") or "")
    return [
        (
            cur,
            ExternalTxn(
                id=f"receive:{r.get('receiveId')}",
                posted=_date(r.get("completed") or r.get("created")) or fallback,
                amount=amount,
                payee=payee,
                description=desc,
                memo="; ".join(memo_bits),
                pending=str(r.get("state") or "").upper() != "COMPLETED",
            ),
        )
    ]


def invoice_txns(i: dict[str, Any], event_dates: dict[str, dt.date]) -> list[tuple[str, ExternalTxn]]:
    # Only settled invoices post. Invoice receipts and receive-request receives
    # are disjoint API surfaces, so no cross-dedupe is needed.
    if str(i.get("state") or "").upper() != "PAID":
        return []
    amount, cur = _money(i.get("amount"))
    if amount is None:
        return []
    # The API exposes no settlement timestamp for invoices; the invoice.updated
    # event (the PAID transition) is the best source within the available event window.
    # Older paid invoices fall back to issuance date — the only date they have.
    posted = event_dates.get(str(i.get("invoiceId"))) or _date(i.get("created"))
    if posted is None:
        return []
    return [
        (
            cur,
            ExternalTxn(
                id=f"invoice:{i.get('invoiceId')}",
                posted=posted,
                amount=amount,
                payee="Invoice paid",
                description=str(i.get("description") or ""),
            ),
        )
    ]


def payment_txns(p: dict[str, Any], fallback: dt.date) -> list[tuple[str, ExternalTxn]]:
    state = str(p.get("state") or "").upper()
    if state not in ("PENDING", "COMPLETED"):
        return []
    amount, cur = _money(p.get("totalAmount") or p.get("amount"))
    if amount is None:
        return []
    payee = "Lightning payment" if "lightning" in p else "Onchain payment" if "onchain" in p else "Payment"
    memo_bits = []
    fee, fee_cur = _money(p.get("totalFee"))
    if fee:
        memo_bits.append(f"fee {fee} {fee_cur}")
    txid = (p.get("onchain") or {}).get("transactionId")
    if txid:
        memo_bits.append(f"txid {txid}")
    return [
        (
            cur,
            ExternalTxn(
                id=f"payment:{p.get('paymentId')}",
                posted=_date(p.get("completed") or p.get("created")) or fallback,
                amount=-amount,
                payee=payee,
                memo="; ".join(memo_bits),
                pending=state == "PENDING",
            ),
        )
    ]


def exchange_txns(q: dict[str, Any], fallback: dt.date) -> list[tuple[str, ExternalTxn]]:
    if str(q.get("state") or "").upper() != "COMPLETED":
        return []
    src, src_cur = _money(q.get("source"))
    tgt, tgt_cur = _money(q.get("target"))
    if src is None or tgt is None:
        return []
    fee, fee_cur = _money(q.get("fee"))
    src_total = src + fee if fee and fee_cur == src_cur else src
    if tgt_cur == "BTC":
        title = "Bought bitcoin"
    elif src_cur == "BTC":
        title = "Sold bitcoin"
    else:
        title = f"Exchanged {src_cur} for {tgt_cur}"
    rate = q.get("conversionRate") or {}
    memo_bits = [f"{src} {src_cur} -> {tgt} {tgt_cur}"]
    if rate.get("amount"):
        memo_bits.append(f"rate 1 {rate.get('sourceCurrency')} = {rate.get('amount')} {rate.get('targetCurrency')}")
    if fee:
        memo_bits.append(f"fee {fee} {fee_cur}")
    posted = _date(q.get("completed") or q.get("created")) or fallback
    memo = "; ".join(memo_bits)
    qid = q.get("id")
    return [
        (src_cur, ExternalTxn(id=f"exchange:{qid}:src", posted=posted, amount=-src_total, payee=title, memo=memo)),
        (tgt_cur, ExternalTxn(id=f"exchange:{qid}:tgt", posted=posted, amount=tgt, payee=title, memo=memo)),
    ]


def _money(m: Any) -> tuple[Decimal | None, str]:
    if not isinstance(m, dict):
        return None, "USD"
    return _dec_or_none(m.get("amount")), str(m.get("currency") or "USD").upper()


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
    if not v:
        return None
    try:
        return dt.datetime.fromisoformat(str(v)).date()
    except ValueError:
        return None
