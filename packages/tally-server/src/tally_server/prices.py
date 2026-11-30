"""Explicit, server-side BTC/USD quote refreshes. The journal owns the result."""

from __future__ import annotations

import datetime as dt
import re
from decimal import Decimal

import httpx
from tally_core import layout
from tally_core.journal_lock import PRICES_LOCK_NAME, file_lock
from tally_core.writer import Append

from .context import AppContext
from .errors import ApiError

COINBASE_SPOT_URL = "https://api.coinbase.com/v2/prices/BTC-USD/spot"


def fetch_bitcoin_price() -> Decimal:
    """Coinbase's public spot endpoint; no wallet data or credentials leave tally."""
    try:
        response = httpx.get(COINBASE_SPOT_URL, timeout=10.0)
        response.raise_for_status()
        data = response.json()["data"]
        amount = data["amount"]
        if data["currency"] != "USD" or data.get("base", "BTC") != "BTC":
            raise ValueError("wrong currency pair")
        if not isinstance(amount, str) or not re.fullmatch(r"[0-9]{1,12}(?:\.[0-9]{1,8})?", amount):
            raise ValueError("invalid price")
        price = Decimal(amount)
        if price <= 0:
            raise ValueError("non-positive price")
        return price
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as e:
        raise ApiError(
            "price_unavailable",
            "Bitcoin price could not be refreshed from Coinbase. The saved price is unchanged. Try again later.",
            502,
        ) from e


def refresh_bitcoin_price(c: AppContext) -> dict:
    # Serialize fetch and write per book so concurrent refreshes cannot land in reverse order, but under the prices
    # lock rather than the journal lock: the fetch can take 10 s, and readers wait for the journal lock (#181).
    with file_lock(c.ledger.journal_dir / PRICES_LOCK_NAME):
        price = fetch_bitcoin_price()
        observed = dt.datetime.now(dt.UTC)
        with c.writer.batch("tally: refresh BTC/USD price from Coinbase") as batch:
            # hledger's current valuation uses the server-local day, not the UTC day.
            date = c.ledger.today.isoformat()
            target = layout.PRICES if c.ledger.multi_file else c.ledger.journal.name
            batch.apply(
                [
                    Append(
                        target, f"; Coinbase BTC/USD spot, retrieved {observed.isoformat()}\nP {date} BTC ${price:f}\n"
                    )
                ]
            )
    return {
        "commodity": "BTC",
        "currency": "USD",
        "price": str(price),
        "date": date,
        "retrieved_at": observed.isoformat(),
        "source": "Coinbase",
        "files": batch.result.files,
        "commit": batch.result.commit,
    }
