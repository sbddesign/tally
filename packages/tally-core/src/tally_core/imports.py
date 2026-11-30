"""Exact, balanced postings for structured imports. No journal syntax is accepted as an amount."""

from __future__ import annotations

import datetime as dt
import re
from collections import Counter, defaultdict
from decimal import Decimal, localcontext

from .models import LedgerError
from .writer import Append, JournalWriter, format_transaction


def posting_amount(value: str, currency: str) -> tuple[Decimal, str]:
    if not isinstance(value, str) or not re.fullmatch(r"[+-]?\d{1,24}(?:\.\d{1,18})?", value):
        raise LedgerError("posting amount must be a signed decimal string (no rounding or expressions)")
    if not isinstance(currency, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9._-]{0,19}|\$", currency):
        raise LedgerError("invalid posting currency")
    currency = currency.upper()
    with localcontext() as ctx:
        ctx.prec = 60
        amount = Decimal(value)
        if currency in {"SAT", "SATS", "MSAT", "MSATS"}:
            amount *= Decimal("0.00000000001" if currency.startswith("M") else "0.00000001")
            currency = "BTC"
        if currency == "BTC" and amount.normalize().as_tuple().exponent < -11:
            raise LedgerError("BTC amounts cannot be smaller than one millisatoshi (11 decimal places)")
    return amount, "USD" if currency == "$" else currency


def exact_money(amount: Decimal, currency: str) -> str:
    # Preserve fractions of a satoshi (Lightning msats), while keeping conventional minimum display precision.
    with localcontext() as ctx:
        ctx.prec = 60
        places = max(8 if currency == "BTC" else 2, -amount.normalize().as_tuple().exponent)
    return f"${amount:,.{places}f}" if currency == "USD" else f"{amount:.{places}f} {currency}"


def balanced_postings(postings: list[dict[str, str]]) -> list[tuple[str, str]]:
    if not isinstance(postings, list) or not 1 <= len(postings) <= 100:
        raise LedgerError("supply 1–100 postings")
    parsed = []
    missing = None
    totals = defaultdict(Decimal)
    with localcontext() as ctx:
        ctx.prec = 60
        for i, p in enumerate(postings):
            if not isinstance(p, dict) or set(p) - {"account", "amount", "currency", "balance"}:
                raise LedgerError("each posting accepts only account, amount, currency, balance")
            account = p.get("account")
            if (
                not isinstance(account, str)
                or not account.strip()
                or account != account.strip()
                or account.startswith(("*", "!", "#"))
                or any(ord(c) < 32 or ord(c) == 127 or c in ";=" or (c.isspace() and c != " ") for c in account)
                or "  " in account
                or any(
                    not part
                    or part != part.strip()
                    or part.startswith(("-", "*", "!", "#"))
                    or (part.startswith("(") and part.endswith(")"))
                    or (part.startswith("[") and part.endswith("]"))
                    for part in [account, *account.split(":")]
                )
            ):
                raise LedgerError("posting account must be a plain account name")
            currency = p.get("currency", "USD")
            amount, currency = posting_amount(p.get("amount", "0"), currency)
            balance = None
            if "balance" in p:
                if "amount" not in p:
                    raise LedgerError("a balance assertion requires an explicit posting amount")
                balance, balance_currency = posting_amount(p["balance"], p.get("currency", "USD"))
                if balance_currency != currency:
                    raise LedgerError("balance assertion currency must match its posting")
            if "amount" not in p:
                if missing is not None:
                    raise LedgerError("only one posting may omit amount")
                missing = i
            totals[currency] += amount
            parsed.append((account, amount, currency, balance))
        if len(parsed) == 1 and (parsed[0][3] is None or parsed[0][1]):
            # The model once put a claimed balance in amount, then "balanced" it with an invented
            # equity leg and recorded a transfer (#163 eval). Name the right shape instead.
            raise LedgerError(
                'a single posting is a balance check: set amount to "0" and put the claimed balance in '
                "balance. Do not add a counter posting to balance it; that records a transfer"
            )
        # hledger checks an assertion at its own posting, so a later posting to the same account and
        # currency would move it past the balance the tool promises is the one AFTER the transaction.
        held = Counter((account, currency) for account, _, currency, _ in parsed)
        if any(balance is not None and held[(account, currency)] > 1 for account, _, currency, balance in parsed):
            raise LedgerError(
                "an asserted account may appear only once per currency: put its net movement on one posting"
            )
        if missing is not None:
            account, _, currency, _ = parsed[missing]
            parsed[missing] = (account, -totals[currency], currency, None)
            totals[currency] = Decimal(0)
        if any(totals.values()):
            raise LedgerError("postings must balance exactly in each currency")
        if not any(amount for _, amount, _, _ in parsed) and not any(balance is not None for _, _, _, balance in parsed):
            raise LedgerError("postings must move a non-zero amount or assert a balance")
        return [
            (
                account,
                exact_money(amount, currency) + (f" = {exact_money(balance, currency)}" if balance is not None else ""),
            )
            for account, amount, currency, balance in parsed
        ]


def import_transaction(
    writer: JournalWriter, date: str, description: str, postings: list[dict[str, str]], ext_id: str
) -> str:
    if not isinstance(date, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        raise LedgerError("date must use YYYY-MM-DD")
    dt.date.fromisoformat(date)
    if not isinstance(description, str) or not description.strip() or any(ord(c) < 32 or c == ";" for c in description):
        raise LedgerError("description must be a non-empty single line without semicolons")
    if not isinstance(ext_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9:._/-]{0,255}", ext_id) or ":" not in ext_id:
        raise LedgerError("ext_id must include the original source prefix; do not invent or repair IDs")
    rendered = balanced_postings(postings)
    block = format_transaction(date, description, rendered, tags={"ext_id": ext_id}, status="*")
    with writer.batch(f"tally: import {ext_id}") as batch:
        # Check the source of truth under the same lock as the write: retries and concurrent callers are safe.
        if any(t.tags.get("ext_id") == ext_id for t in writer.ledger.transactions()):
            return f"Already imported: {ext_id}. Journal unchanged."
        batch.apply([Append(writer.target_file("manual", date), block)])
    return f"Recorded:\n{block}"
