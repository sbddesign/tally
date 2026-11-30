"""Import PayPal's balance-affecting reporting rows without touching a bank feed's entries."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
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
    SetupField,
    Snapshot,
)
from ..registry import register
from .client import LIVE, SANDBOX, PayPalClient, RangeTooLarge

LAG = dt.timedelta(hours=3)
PAIR_GRACE = dt.timedelta(days=32)
WALLET = "paypal:balance"  # placeholder replaced with the mapped account by the sync engine
PAYMENT = frozenset(f"T00{n:02d}" for n in range(24))
REFUND = frozenset({"T1106", "T1107", "T1120", "T1201", "T1202", "T1205"})
FEE = frozenset(
    {
        "T0100",
        "T0101",
        "T0102",
        "T0104",
        "T0106",
        "T0107",
        "T0113",
        "T0114",
        "T0115",
        "T0116",
        "T0117",
        "T0118",
        "T1108",
        "T1109",
    }
)
WITHDRAWAL = frozenset({"T0400", "T0401", "T0403"})
FUNDING = frozenset({"T0300", "T0301", "T0302", "T0303"})
WITHDRAWAL_REVERSAL = frozenset({"T1101"})
CONVERSION = frozenset({"T0200", "T0201", "T0202"})
DECIMAL_RE = re.compile(r"^-?(?:[0-9]+|[0-9]*\.[0-9]+)$")
ID_RE = re.compile(r"^[A-Za-z0-9_]{1,24}$")
REFERENCE_RE = re.compile(r"^[A-Za-z0-9_-]{1,24}$")
THREE_DECIMAL = frozenset({"BHD", "JOD", "KWD", "OMR", "TND"})
ZERO_DECIMAL = frozenset({"HUF", "JPY", "TWD"})


def _time(value: Any, label: str) -> dt.datetime:
    if not isinstance(value, str):
        raise ConnectorError(f"PayPal {label} has no timestamp; refusing partial history")
    try:
        parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            raise ValueError("timezone missing")
        return parsed.astimezone(dt.UTC)
    except ValueError as e:
        raise ConnectorError(f"PayPal {label} has an invalid timestamp; refusing partial history") from e


def _money(value: Any, label: str) -> tuple[Decimal, str]:
    if not isinstance(value, dict):
        raise ConnectorError(f"PayPal {label} is missing an amount; refusing partial history")
    currency, raw = value.get("currency_code"), value.get("value")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Z]{3}", currency):
        raise ConnectorError(f"PayPal {label} has an invalid currency; refusing partial history")
    if not isinstance(raw, str) or not DECIMAL_RE.fullmatch(raw):
        raise ConnectorError(f"PayPal {label} is not an exact decimal; refusing partial history")
    try:
        amount = Decimal(raw)
    except InvalidOperation as e:
        raise ConnectorError(f"PayPal {label} is not an exact decimal; refusing partial history") from e
    places = 3 if currency in THREE_DECIMAL else 0 if currency in ZERO_DECIMAL else 2
    fraction = raw.partition(".")[2]
    if any(digit != "0" for digit in fraction[places:]):
        raise ConnectorError(f"PayPal {label} has excess precision for {currency}; refusing rounded imports")
    return amount, currency


def _safe_text(value: Any) -> str:
    """No PayPal-controlled text may create an hledger tag or a new journal line."""
    return " ".join(value.replace(";", " - ").split())[:200] if isinstance(value, str) else ""


@register
class PayPalConnector:
    kind: ClassVar[str] = "paypal"
    capabilities: ClassVar[frozenset[Capability]] = frozenset({Capability.TRANSACTIONS, Capability.BALANCES})
    default_history_days: ClassVar[int] = 0
    history_overlap_days: ClassVar[int] = 33  # recheck missing conversion legs for a full 31-day range plus lag
    matches_transfers: ClassVar[bool] = True
    setup: ClassVar[ConnectorSetup] = ConnectorSetup(
        title="PayPal",
        blurb="Payments, refunds, fees and bank transfers from each PayPal currency balance.",
        fields=(
            SetupField("client_id", "Client ID", secret=False),
            SetupField("client_secret", "Client secret"),
            SetupField("environment", "Environment (live or sandbox)", secret=False, placeholder="sandbox"),
        ),
    )

    @classmethod
    def required_accounts(cls, config: dict, connector_id: str = "paypal") -> list[str]:
        return [
            str(config.get("clearing_account") or f"assets:transfers:{connector_id}"),
            str(config.get("fee_account") or "expenses:fees:paypal"),
            str(config.get("conversion_account") or f"equity:conversion:paypal:{connector_id}"),
        ]

    @classmethod
    def required_account_types(cls, config: dict, connector_id: str = "paypal") -> dict[str, str]:
        return {cls.required_accounts(config, connector_id)[2]: "V"}

    @classmethod
    def prepare_setup(cls, values: dict, *, http: Any = None) -> tuple[str, dict]:
        mode = str(values.get("environment") or "").lower().strip()
        if mode not in ("live", "sandbox"):
            raise ConnectorError("Choose PayPal environment live or sandbox")
        client_id = str(values.get("client_id") or "").strip()
        secret = str(values.get("client_secret") or "").strip()
        client = PayPalClient(client_id, secret, base_url=SANDBOX if mode == "sandbox" else LIVE, http=http)
        # A read checks credentials and both reporting scopes before storing the secret.
        at = dt.datetime.now(dt.UTC) - LAG
        client.balances(at)
        client.transactions(at - dt.timedelta(days=1), at)
        return secret, {"client_id": client_id, "mode": mode}

    def __init__(
        self,
        connector_id: str,
        secret: str,
        config: dict | None = None,
        *,
        client: PayPalClient | None = None,
        now: dt.datetime | None = None,
    ):
        self.connector_id = connector_id
        self.config = config or {}
        mode = self.config.get("mode", "live")
        if mode not in ("live", "sandbox"):
            raise ConnectorError("PayPal feed has no valid environment")
        self.client = client or PayPalClient(
            str(self.config.get("client_id") or ""),
            secret,
            base_url=str(self.config.get("base_url") or (SANDBOX if mode == "sandbox" else LIVE)),
        )
        self.now = now
        self.clearing, self.fees, self.conversion = self.required_accounts(self.config, connector_id)

    def fetch(self, window: DateWindow | None = None, *, balances_only: bool = False) -> Snapshot:
        now = self.now or dt.datetime.now(dt.UTC)
        cutoff = now - LAG
        before = self.client.requests
        response = self.client.balances(cutoff)
        balances = response.get("balances")
        if not isinstance(balances, list) or not response.get("as_of_time") or not response.get("last_refresh_time"):
            raise ConnectorError("PayPal returned malformed balances; refusing partial history")
        as_of = min(
            cutoff,
            _time(response["as_of_time"], "balance as_of_time"),
            _time(response["last_refresh_time"], "balance last_refresh_time"),
        )
        accounts: dict[str, ExternalAccount] = {}
        for row in balances:
            if not isinstance(row, dict):
                raise ConnectorError("PayPal returned malformed currency balance")
            amount, currency = _money(row.get("total_balance"), "total balance")
            if currency != row.get("currency") or currency in accounts:
                raise ConnectorError("PayPal returned duplicate or mismatched currency balance")
            available = row.get("available_balance")
            available_amount = None
            if available:
                available_amount, available_currency = _money(available, "available balance")
                if available_currency != currency:
                    raise ConnectorError("PayPal available balance currency disagrees with total balance")
            accounts[currency] = ExternalAccount(
                id=f"balance:{currency.lower()}",
                institution="PayPal",
                name=f"PayPal balance ({currency})",
                currency=currency,
                balance=amount,
                available_balance=available_amount,
                balance_date=as_of.date(),
                opening_account="equity:unclassified",
            )
        warnings: list[ConnectorWarning] = []
        pending_conversion = False
        if not balances_only:
            start = dt.datetime.combine(
                window.start if window else as_of.date() - dt.timedelta(days=30), dt.time(), dt.UTC
            )
            try:
                oldest = now.replace(year=now.year - 3)
            except ValueError:  # February 29 in a leap year
                oldest = now.replace(year=now.year - 3, day=28)
            if start < oldest:
                raise ConnectorError("PayPal Transaction Search exposes only the previous three years")
            end = min(
                as_of,
                dt.datetime.combine(window.end + dt.timedelta(days=1), dt.time(), dt.UTC) if window else as_of,
            )
            if start < end:
                rows = self._history(start, end)
                conversions: dict[tuple[str, str], list[dict]] = defaultdict(list)
                for row in rows:
                    info = row["transaction_info"]
                    code = info.get("transaction_event_code")
                    if code in CONVERSION:
                        ref = info.get("paypal_reference_id")
                        if not isinstance(ref, str) or not REFERENCE_RE.fullmatch(ref):
                            raise ConnectorError("PayPal conversion has no stable reference ID")
                        conversions[(ref, code)].append(row)
                    else:
                        self._add(accounts, row)
                for (ref, _code), pair in conversions.items():
                    if len(pair) == 1:
                        initiated = _time(pair[0]["transaction_info"].get("transaction_initiation_date"), "conversion")
                        if as_of - initiated > PAIR_GRACE:
                            raise ConnectorError(f"PayPal conversion {ref} still lacks its other currency leg")
                        pending_conversion = True
                        warnings.append(
                            ConnectorWarning(
                                title="PayPal conversion is incomplete",
                                code="paypal_conversion_pending",
                                message="One currency leg has not appeared in Transaction Search yet; refresh after the reporting lag.",
                                item_id=ref,
                                date=initiated.date(),
                            )
                        )
                        continue
                    if len(pair) != 2:
                        raise ConnectorError(f"PayPal conversion {ref} has {len(pair)} legs, expected two")
                    legs = [_money(row["transaction_info"].get("transaction_amount"), "conversion") for row in pair]
                    if legs[0][1] == legs[1][1] or legs[0][0] * legs[1][0] >= 0:
                        raise ConnectorError(f"PayPal conversion {ref} has inconsistent currency legs")
                    for row in pair:
                        self._add(accounts, row, conversion_ref=ref)
        if pending_conversion:
            # A missing leg is already inside a reported balance. Importing the other rows without it would
            # seed that amount into the first opening balance, then double count it when the pair arrives.
            # Return no accounts: the sync leaves all journal entries and assertions untouched and retries
            # from each link's previous window on the next run.
            accounts = {}
        return Snapshot(
            connector_id=self.connector_id,
            fetched_at=now,
            window=window,
            accounts=list(accounts.values()),
            warnings=warnings,
            requests_used=self.client.requests - before,
        )

    def _history(self, start: dt.datetime, end: dt.datetime) -> list[dict]:
        rows: list[dict] = []
        seen: dict[str, dict] = {}
        while start < end:
            stop = min(start + dt.timedelta(days=31), end)
            for row in self._range(start, stop):
                info = row["transaction_info"]
                identity = info["transaction_id"]
                if identity in seen:
                    # Query bounds meet at a second; PayPal may include that boundary in both windows.
                    if seen[identity] != row:
                        raise ConnectorError(f"PayPal changed balance-affecting ID {identity} across windows")
                    continue
                seen[identity] = row
                rows.append(row)
            start = stop
        return rows

    def _range(self, start: dt.datetime, end: dt.datetime) -> list[dict]:
        try:
            return self.client.transactions(start, end)
        except RangeTooLarge as e:
            middle = (start + (end - start) / 2).replace(microsecond=0)
            if middle <= start or middle >= end:
                raise ConnectorError("PayPal has too many transactions in one second; cannot read full history") from e
            return [*self._range(start, middle), *self._range(middle, end)]

    def _add(self, accounts: dict[str, ExternalAccount], row: dict, conversion_ref: str | None = None) -> None:
        info = row["transaction_info"]
        identity, code = info.get("transaction_id"), info.get("transaction_event_code")
        if not isinstance(identity, str) or not ID_RE.fullmatch(identity):
            raise ConnectorError("PayPal transaction has no stable ID")
        gross, currency = _money(info.get("transaction_amount"), f"transaction {identity}")
        fee = info.get("fee_amount")
        fee_amount = _money(fee, f"fee on {identity}")[0] if fee else Decimal(0)
        if fee and fee.get("currency_code") != currency:
            raise ConnectorError(f"PayPal {identity} has a fee in another currency; require a separate fee row")
        if code not in PAYMENT | REFUND | FEE | WITHDRAWAL | FUNDING | WITHDRAWAL_REVERSAL | CONVERSION:
            raise ConnectorError(f"PayPal event code {code!r} is unsupported; refusing partial history")
        status = info.get("transaction_status")
        if status not in ("P", "S", "D", "V"):
            raise ConnectorError(f"PayPal {identity} has an unknown transaction status")
        if code in WITHDRAWAL and gross >= 0:
            raise ConnectorError(f"PayPal withdrawal {identity} did not debit the balance")
        if code in FUNDING and gross <= 0:
            raise ConnectorError(f"PayPal funding {identity} did not credit the balance")
        when = _time(info.get("transaction_initiation_date"), f"transaction {identity}").date()
        immutable = hashlib.sha256(
            json.dumps(
                [identity, code, info["transaction_initiation_date"], str(gross), currency], separators=(",", ":")
            ).encode()
        ).hexdigest()
        account = accounts.get(currency)
        if account is None:
            raise ConnectorError(f"PayPal {identity} uses {currency}, missing from reported balances")
        if conversion_ref:
            counter = self.conversion
            payee = "PayPal currency conversion"
        elif code in WITHDRAWAL | FUNDING | WITHDRAWAL_REVERSAL:
            counter = self.clearing
            payee = "PayPal bank withdrawal" if code in WITHDRAWAL else "PayPal bank transfer"
        elif code in FEE:
            counter = self.fees
            payee = "PayPal fee"
        else:
            counter = "equity:unclassified"
            payee = _safe_text(info.get("transaction_subject")) or "PayPal payment or refund"
        tags = {"paypal_code": code, "paypal_identity": immutable, "paypal_status": status}
        if conversion_ref:
            tags["paypal_conversion"] = conversion_ref
        if code in WITHDRAWAL | FUNDING:
            tags["transfer"] = identity
            tags["transfer_expected"] = when.isoformat()
        if code in WITHDRAWAL_REVERSAL:
            reference = info.get("paypal_reference_id")
            if not isinstance(reference, str) or not REFERENCE_RE.fullmatch(reference):
                raise ConnectorError(f"PayPal withdrawal reversal {identity} has no original reference")
            tags["transfer"] = reference
        account.transactions.append(
            ExternalTxn(
                id=identity,
                posted=when,
                amount=gross,
                payee=payee,
                memo="",
                postings=[
                    ExternalPosting(account=WALLET, amount=gross),
                    ExternalPosting(account=counter, amount=-gross),
                ],
                tags=tags,
                pending=status == "P",
            )
        )
        if fee_amount:
            account.transactions.append(
                ExternalTxn(
                    id=f"{identity}:fee",
                    posted=when,
                    amount=fee_amount,
                    payee="PayPal processing fee",
                    postings=[
                        ExternalPosting(account=WALLET, amount=fee_amount),
                        ExternalPosting(account=self.fees, amount=-fee_amount),
                    ],
                    tags={
                        "paypal_code": code,
                        "paypal_identity": hashlib.sha256(f"{immutable}:{fee_amount}:{currency}".encode()).hexdigest(),
                        "paypal_status": status,
                    },
                    pending=status == "P",
                )
            )
