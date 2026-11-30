"""Stripe -> Snapshot (#176).

Stripe keeps one balance per currency, so each currency is one external account ("balance:usd", ...) whose
reported balance is `available + pending` from GET /v1/balance. History is the balance-transaction list: every row
that moved the payments balance, pending ones included, because Stripe counts them in `pending`.

Each balance transaction `txn_…` becomes up to three entries, so a deposit's contents are visible:

- `txn_…`: the gross `amount`, against its counterpart by type (TYPES below): sales, refunds and disputes go to
  equity:unclassified like every import; payouts and top-ups go to a clearing account ("on the way to/from the bank")
  that the bank feed's deposit is later filed to, so the money is never counted twice; Stripe's own service charges
  go to the fee account; reserve holds go to a reserve account inside Stripe.
- `txn_…:fee`: the processing fees in `fee_details`, to the fee account.
- `txn_…:fee:tax`: tax on those fees, to equity:unclassified for the agent to file.

Together they sum to the row's `net`. For automatic payouts Stripe can list what was paid out; once it can
(`reconciliation_status` completed), a note with no postings, `po_…:breakdown`, records the contents. Imported rows
are never rewritten. Types tally does not model (Connect, Issuing, Treasury, ...) and any type it does not know fail
the fetch instead of landing silently in the books. Amounts come from integer minor units, never floats.
"""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any, ClassVar

from ..base import (
    Capability,
    ConnectorError,
    ConnectorSetup,
    ConnectorWarning,
    DateWindow,
    ExternalAccount,
    ExternalPosting,
    ExternalTxn,
    Forbidden,
    SetupField,
    Snapshot,
)
from ..registry import register
from .client import DEFAULT_BASE_URL, StripeClient, key_mode

WALLET = "stripe:balance"  # placeholder for the linked ledger account in ExternalPosting lists
# Per feed, so two Stripe accounts never close each other's payouts; "{id}" is the feed id.
DEFAULT_ACCOUNTS = {
    "clearing_account": "assets:transfers:{id}",
    "fee_account": "expenses:fees:stripe",
    "reserve_account": "assets:{id}:reserved",
}
READS = 3  # balance, history, balance: retry while the account moves, then fall back to Stripe's clock
BREAKDOWN_LOOKBACK = dt.timedelta(days=14)  # Stripe may finish listing a payout's contents days after it is created
BREAKDOWN_LABELS = {"sales": "payments", "service_fee": "Stripe service fees", "reserve": "reserves", "other": "other"}
PAYOUT_LOOKBACK = dt.timedelta(days=60)  # payouts referenced by a failure or reversal can predate the window

SALES, TRANSFER, SERVICE_FEE, FEE_TAX, RESERVE, OTHER, UNSUPPORTED = (
    "sales",
    "transfer",
    "service_fee",
    "fee_tax",
    "reserve",
    "other",
    "unsupported",
)
# All 52 balance-transaction types in the 2026-09-30 API reference. Anything not listed fails the fetch.
TYPES: dict[str, str] = {
    **dict.fromkeys(
        (
            "charge",
            "payment",
            "refund",
            "payment_refund",
            "payment_failure_refund",
            "payment_reversal",
            "refund_failure",
            "adjustment",
            "payment_unreconciled",
            "stripe_balance_payment_debit",
            "stripe_balance_payment_debit_reversal",
        ),
        SALES,
    ),
    **dict.fromkeys(("payout", "payout_cancel", "payout_failure", "topup", "topup_reversal"), TRANSFER),
    **dict.fromkeys(("stripe_fee", "stripe_fx_fee"), SERVICE_FEE),
    "tax_fee": FEE_TAX,
    **dict.fromkeys(
        (
            "reserve_hold",
            "reserve_release",
            "reserved_funds",
            "payout_minimum_balance_hold",
            "payout_minimum_balance_release",
            "payment_network_reserve_hold",
            "payment_network_reserve_release",
            "advance",
            "advance_funding",
        ),
        RESERVE,
    ),
    **dict.fromkeys(("contribution", "climate_order_purchase", "climate_order_refund", "fee_credit_funding"), OTHER),
    **dict.fromkeys(
        (
            "application_fee",
            "application_fee_refund",
            "connect_collection_transfer",
            "reserve_transaction",
            "transfer",
            "transfer_cancel",
            "transfer_failure",
            "transfer_refund",
            "inbound_transfer",
            "inbound_transfer_reversal",
            "issuing_authorization_hold",
            "issuing_authorization_release",
            "issuing_dispute",
            "issuing_dispute_provisional_credit",
            "issuing_dispute_provisional_credit_reversal",
            "issuing_transaction",
            "tax_fund",
            "obligation_outbound",
            "obligation_reversal_inbound",
            "anticipation_repayment",
        ),
        UNSUPPORTED,
    ),
}
PAYEES = {
    "payout": "Stripe payout to bank",
    "payout_cancel": "Stripe payout canceled",
    "payout_failure": "Stripe payout failed",
    "topup": "Stripe top-up from bank",
    "topup_reversal": "Stripe top-up reversed",
    "stripe_fee": "Stripe service fee",
    "stripe_fx_fee": "Stripe currency conversion fee",
    "tax_fee": "Tax on Stripe fees",
}
# ISO 4217 exponents where Stripe's minor unit is not the cent (https://docs.stripe.com/currencies).
ZERO_DECIMAL = frozenset("bif clp djf gnf jpy kmf krw mga pyg rwf vnd vuv xaf xof xpf".split())
# Stripe lists UGX as zero-decimal yet says to represent it as two-decimal: refuse it until a real account settles it.
AMBIGUOUS = frozenset({"ugx"})
THREE_DECIMAL = frozenset("bhd jod kwd omr tnd".split())


def minor_to_decimal(value: Any, currency: str, what: str) -> Decimal:
    if type(value) is not int:  # bool is an int subclass; floats would lose exactness
        raise ConnectorError(f"Stripe {what} is not an integer amount in minor units; refusing partial history")
    cur = currency.lower()
    if cur in AMBIGUOUS:
        raise ConnectorError(f"Stripe {what} is in {currency.upper()}, whose minor unit tally has not confirmed yet")
    exponent = 0 if cur in ZERO_DECIMAL else 3 if cur in THREE_DECIMAL else 2
    return Decimal(value).scaleb(-exponent)


def _date(ts: Any, what: str) -> dt.date:
    if type(ts) is not int:
        raise ConnectorError(f"Stripe {what} has no timestamp; refusing partial history")
    return dt.datetime.fromtimestamp(ts, dt.UTC).date()


def _currency(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value.isalpha() or not 3 <= len(value) <= 4:
        raise ConnectorError(f"Stripe {what} has no valid currency; refusing partial history")
    return value.upper()


def _text(value: Any) -> str:
    return " ".join(str(value).split()) if isinstance(value, str) else ""


@register
class StripeConnector:
    kind: ClassVar[str] = "stripe"
    capabilities: ClassVar[frozenset[Capability]] = frozenset({Capability.TRANSACTIONS, Capability.BALANCES})
    # A new link imports from today: earlier Stripe deposits are usually already filed as income in the bank feed,
    # and importing their charges too would count that revenue twice. Pick an earlier date on the link on purpose.
    default_history_days: ClassVar[int] = 0
    matches_transfers: ClassVar[bool] = True
    setup: ClassVar[ConnectorSetup] = ConnectorSetup(
        title="Stripe",
        blurb="Payments, refunds, fees and payouts from a Stripe balance, one account per currency.",
        fields=(
            SetupField(
                "api_key",
                "Restricted API key",
                placeholder="rk_live_… or rk_test_…",
                help="In the Stripe Dashboard, create a restricted key with Read on Balance and Payouts and None on "
                "everything else. Full secret keys (sk_…) are refused.",
            ),
        ),
    )

    @classmethod
    def required_accounts(cls, config: dict, connector_id: str = "stripe") -> list[str]:
        return [str(config.get(name) or default.format(id=connector_id)) for name, default in DEFAULT_ACCOUNTS.items()]

    @classmethod
    def prepare_setup(cls, values: dict, *, http: Any = None) -> tuple[str, dict]:
        """Refuse anything but a restricted key, then check it reads the balance before it is stored."""
        key = (values.get("api_key") or "").strip()
        mode = key_mode(key)
        try:
            StripeClient(key, http=http).balance()
        except Forbidden as e:
            raise ConnectorError(f"{e}. Give the restricted key Read on Balance and Payouts.") from e
        return key, {"mode": mode}

    def __init__(
        self, connector_id: str, secret: str, config: dict | None = None, *, client: StripeClient | None = None
    ):
        self.connector_id = connector_id
        self.config = config or {}
        self.client = client or StripeClient(secret, base_url=str(self.config.get("base_url") or DEFAULT_BASE_URL))
        self.accounts = dict(zip(DEFAULT_ACCOUNTS, self.required_accounts(self.config, connector_id), strict=True))
        if self.config.get("mode") and self.client.mode != self.config["mode"]:
            raise ConnectorError(
                f"this feed is a {self.config['mode']}-mode feed but its key is {self.client.mode}-mode"
            )

    # ------------------------------------------------------------------ fetch
    def fetch(self, window: DateWindow | None = None, *, balances_only: bool = False) -> Snapshot:
        now = dt.datetime.now(dt.UTC)
        today = now.date()
        before = self.client.requests
        warnings: list[ConnectorWarning] = []
        since = None
        if window is not None:
            since = int(dt.datetime.combine(window.start, dt.time(), dt.UTC).timestamp())
        balances, rows = self._read(since, history=not balances_only)
        accounts = {cur: self._account(cur, amount, today) for cur, amount in balances.items()}
        if not balances_only:
            payouts = self._payouts(rows, since)
            for row in rows:
                cur = _currency(row.get("currency"), f"balance transaction {row.get('id')}")
                if row.get("balance_type", "payments") != "payments":
                    warnings.append(_other_balance_warning(row, cur, today))
                    continue
                acct = accounts.get(cur) or accounts.setdefault(cur, self._account(cur, Decimal("0"), today))
                acct.transactions.extend(self._entries(row, cur, payouts))
            for payout in payouts.values():
                note = self._breakdown(payout, warnings)
                if note is not None:
                    cur = _currency(payout.get("currency"), f"payout {payout['id']}")
                    acct = accounts.get(cur) or accounts.setdefault(cur, self._account(cur, Decimal("0"), today))
                    acct.transactions.append(note)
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

    def _read(self, since: int | None, history: bool) -> tuple[dict[str, Decimal], list[dict]]:
        """The balance and the history that explains it. Rows created after the balance was read (by Stripe's own
        clock) are left for the next refresh, whose overlap fetches them: otherwise a sale landing mid-read would
        be in the history but not the balance, and a first sync would seed a wrong opening for good."""
        for _ in range(READS):
            balances = self._balances()
            if not history:
                return balances, []
            cutoff = self.client.server_time or int(dt.datetime.now(dt.UTC).timestamp())
            rows = self.client.balance_transactions(since)
            if self._balances() == balances:
                return balances, rows  # nothing moved during the list: every listed row is in this balance
        # A busy account kept moving: keep only rows from before the balance read's second (Stripe's clock); a row
        # in that same second may then be missing from this refresh, and the next refresh's overlap brings it.
        return balances, [r for r in rows if type(r.get("created")) is not int or r["created"] < cutoff]

    def _balances(self) -> dict[str, Decimal]:
        """available + pending per currency: what the payments balance transactions add up to."""
        bal = self.client.balance()
        if not isinstance(bal, dict) or bal.get("object") != "balance":
            raise ConnectorError("Stripe returned a malformed balance; refusing partial history")
        totals: dict[str, Decimal] = {}
        for part in ("available", "pending"):
            entries = bal.get(part)
            if not isinstance(entries, list):
                raise ConnectorError(f"Stripe balance has no {part} list; refusing partial history")
            for entry in entries:
                cur = _currency((entry or {}).get("currency"), f"{part} balance")
                totals[cur] = totals.get(cur, Decimal("0")) + minor_to_decimal(
                    entry.get("amount"), cur, f"{part} balance"
                )
        return totals

    @staticmethod
    def _account(currency: str, balance: Decimal, today: dt.date) -> ExternalAccount:
        return ExternalAccount(
            id=f"balance:{currency.lower()}",
            institution="Stripe",
            name=f"Stripe balance ({currency})",
            currency=currency,
            balance=balance,
            balance_date=today,
            opening_account="equity:unclassified",  # sales not yet paid out at the link belong in income
        )

    def _payouts(self, rows: list[dict], since: int | None) -> dict[str, dict]:
        """Payout objects for every payout a row refers to: arrival date, automatic, reconciliation status."""
        wanted = {
            row["source"]
            for row in rows
            if TYPES.get(row.get("type")) == TRANSFER and str(row.get("source") or "").startswith("po_")
        }
        lookback = None if since is None else since - int(PAYOUT_LOOKBACK.total_seconds())
        recent = None if since is None else since - int(BREAKDOWN_LOOKBACK.total_seconds())
        listed = self.client.payouts(lookback)  # even with a quiet window: a late breakdown may now be ready
        # Payouts a row refers to, plus recent automatic ones whose contents Stripe may only now be able to list.
        payouts = {
            p["id"]: p
            for p in listed
            if p["id"] in wanted
            or (
                p.get("automatic") is True
                and (recent is None or (type(p.get("created")) is int and p["created"] >= recent))
            )
        }
        for missing in sorted(wanted - payouts.keys()):
            payout = self.client.payout(missing)
            if not isinstance(payout, dict) or payout.get("id") != missing:
                raise ConnectorError(f"Stripe returned a malformed payout for {missing}; refusing partial history")
            payouts[missing] = payout
        return payouts

    def _entries(self, row: dict, cur: str, payouts: dict[str, dict]) -> list[ExternalTxn]:
        tid = row.get("id")
        if not isinstance(tid, str) or not tid.startswith("txn_"):
            raise ConnectorError("Stripe balance transaction without a txn_ id; refusing partial history")
        kind = row.get("type")
        cls = TYPES.get(kind) if isinstance(kind, str) else None
        if cls is None:
            raise ConnectorError(
                f"Stripe balance transaction {tid} has type {kind!r}, unknown to tally; refusing to guess"
            )
        if cls == UNSUPPORTED:
            raise ConnectorError(
                f"Stripe balance transaction {tid} is a {kind} (Connect, Issuing, Treasury or similar), which tally "
                "does not import yet; refusing partial history"
            )
        amount = minor_to_decimal(row.get("amount"), cur, f"amount of {tid}")
        fee = minor_to_decimal(row.get("fee"), cur, f"fee of {tid}")
        if minor_to_decimal(row.get("net"), cur, f"net of {tid}") != amount - fee:
            raise ConnectorError(f"Stripe balance transaction {tid} has net != amount - fee; refusing partial history")
        posted = _date(row.get("created"), tid)
        source = str(row.get("source") or "")
        tags = {"stripe_type": kind, **({"stripe_source": source} if source else {})}
        description = _text(row.get("description"))
        entries: list[ExternalTxn] = []
        if amount:
            payee = PAYEES.get(kind) or description or kind.replace("_", " ").capitalize()
            entry = ExternalTxn(id=tid, posted=posted, amount=amount, payee=payee, tags=tags)
            if description and description != payee:
                entry.memo = description
            counter = {
                TRANSFER: self.accounts["clearing_account"],
                SERVICE_FEE: self.accounts["fee_account"],
                RESERVE: self.accounts["reserve_account"],
            }.get(cls)
            if counter:
                entry.postings = [
                    ExternalPosting(account=WALLET, amount=amount),
                    ExternalPosting(account=counter, amount=-amount),
                ]
            if cls == TRANSFER:
                entry.tags.update(self._transfer_tags(kind, source, posted, payouts))
            entries.append(entry)
        entries.extend(self._fee_entries(row, tid, cur, posted, fee, tags))
        return entries

    def _transfer_tags(self, kind: str, source: str, posted: dt.date, payouts: dict[str, dict]) -> dict[str, str]:
        """The engine's transfer matcher pairs these with the bank row (tally_server.sync.transfers)."""
        tags = {"transfer": source or kind}
        if kind in ("payout", "topup"):
            expected = posted
            payout = payouts.get(source)
            if payout is not None:
                expected = _date(payout.get("arrival_date"), f"payout {source}")
            tags["transfer_expected"] = expected.isoformat()
        return tags  # a cancel, failure or reversal shares the transfer id and closes it

    def _fee_entries(
        self, row: dict, tid: str, cur: str, posted: dt.date, fee: Decimal, tags: dict[str, str]
    ) -> list[ExternalTxn]:
        details = row.get("fee_details")
        if not isinstance(details, list) or (fee and not details):
            raise ConnectorError(f"Stripe balance transaction {tid} has fees without fee_details; refusing to guess")
        groups: dict[str, list[tuple[Decimal, str]]] = {}
        for detail in details:
            dtype = (detail or {}).get("type")
            dcur = _currency((detail or {}).get("currency"), f"fee of {tid}")
            if dcur != cur:
                raise ConnectorError(f"Stripe fee on {tid} is in {dcur}, not {cur}; refusing to guess")
            groups.setdefault(dtype, []).append(
                (minor_to_decimal(detail.get("amount"), cur, f"fee of {tid}"), _text(detail.get("description")))
            )
        if sum((a for items in groups.values() for a, _ in items), Decimal("0")) != fee:
            raise ConnectorError(f"Stripe fee_details on {tid} do not add up to its fee; refusing partial history")
        entries = []
        for dtype, items in groups.items():
            total = sum((a for a, _ in items), Decimal("0"))
            notes = "; ".join(dict.fromkeys(d for _, d in items if d))
            if dtype == "stripe_fee":
                entries.append(
                    ExternalTxn(
                        id=f"{tid}:fee",
                        posted=posted,
                        amount=-total,
                        payee="Stripe fee",
                        memo=notes,
                        tags=dict(tags),
                        postings=[
                            ExternalPosting(account=WALLET, amount=-total),
                            ExternalPosting(account=self.accounts["fee_account"], amount=total),
                        ],
                    )
                )
            elif dtype == "tax":
                entries.append(
                    ExternalTxn(
                        id=f"{tid}:fee:tax",
                        posted=posted,
                        amount=-total,
                        payee="Tax on Stripe fees",
                        memo=notes,
                        tags=dict(tags),
                    )
                )
            else:  # application_fee is Connect; anything else is new to tally
                raise ConnectorError(f"Stripe fee type {dtype!r} on {tid} is not supported; refusing to guess")
        return [e for e in entries if e.amount]

    def _breakdown(self, payout: dict, warnings: list[ConnectorWarning]) -> ExternalTxn | None:
        """What an automatic payout contained, as a note, once Stripe can list it. Never edits imported rows. The note
        is permanent, so it is only written when the listing adds up exactly to the payout."""
        if not (payout.get("automatic") is True and payout.get("reconciliation_status") == "completed"):
            return None
        po = payout["id"]
        cur = _currency(payout.get("currency"), f"payout {po}")
        members = [m for m in self.client.payout_transactions(po) if m.get("type") != "payout"]
        problem = None
        try:
            if any(TYPES.get(m.get("type")) in (None, UNSUPPORTED) for m in members):
                problem = "it lists a balance transaction type tally does not import"
            elif any(
                m.get("currency") != cur.lower() or m.get("balance_type", "payments") != "payments" for m in members
            ):
                problem = "it lists rows in another currency or balance"
            elif sum((minor_to_decimal(m.get("net"), cur, f"net of {m.get('id')}") for m in members), Decimal("0")) != (
                minor_to_decimal(payout.get("amount"), cur, f"payout {po}")
            ):
                problem = "its rows do not add up to the payout amount"
        except ConnectorError as e:
            problem = str(e)
        if problem:
            warnings.append(
                ConnectorWarning(
                    title="Stripe payout contents not recorded",
                    code="stripe_breakdown_mismatch",
                    message="Stripe's list of what these payouts contained did not check out, so no breakdown note "
                    "was written. The payouts themselves are imported as usual.",
                    item_id=f"{po}: {problem}",
                    external_account_id=f"balance:{cur.lower()}",
                    date=_date(payout.get("arrival_date"), f"payout {po}"),
                )
            )
            return None
        totals: dict[str, Decimal] = {}
        fees = Decimal("0")
        for m in members:
            label = BREAKDOWN_LABELS.get(TYPES.get(m.get("type")) or "", "other")
            if m.get("type") in ("refund", "payment_refund", "refund_failure", "payment_failure_refund"):
                label = "refunds"
            elif m.get("type") == "adjustment":
                label = "disputes and adjustments"
            totals[label] = totals.get(label, Decimal("0")) + minor_to_decimal(
                m.get("amount"), cur, f"amount of {m.get('id')}"
            )
            fees += minor_to_decimal(m.get("fee"), cur, f"fee of {m.get('id')}")
        order = ["payments", "refunds", "disputes and adjustments", "Stripe service fees", "reserves", "other"]
        summary = ", ".join(f"{label} {totals[label]}" for label in order if label in totals)
        return ExternalTxn(
            id=f"{po}:breakdown",
            posted=_date(payout.get("arrival_date"), f"payout {po}"),
            amount=Decimal("0"),
            payee=f"Stripe payout {po} breakdown",
            memo=f"{len(members)} transactions: {summary}; fees {fees} {cur}",
            tags={"payout": po},
            memo_only=True,
            comments=[f"txn: {m['id']}" for m in members],
        )


def _other_balance_warning(row: dict, cur: str, today: dt.date) -> ConnectorWarning:
    return ConnectorWarning(
        title="Stripe activity outside the payments balance",
        code="stripe_other_balance",
        message=(
            "These balance transactions moved an Issuing, reserve or prefunding balance, which tally does not import. "
            "The payments balance tally checks against does not include them."
        ),
        item_id=str(row.get("id")),
        external_account_id=f"balance:{cur.lower()}",
        date=_date(row.get("created"), str(row.get("id"))) if type(row.get("created")) is int else today,
    )
