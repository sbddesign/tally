"""Low-level ledger endpoints mirroring tally_core.Ledger."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from tally_core.models import Amount

from ..auth import Authed
from ..context import AppContext, ctx
from ..prices import refresh_bitcoin_price

router = APIRouter(tags=["ledger"], dependencies=[Authed])


def _amounts(amts: list[Amount]) -> dict:
    return {"amounts": [a.to_dict() for a in amts], "text": ", ".join(str(a) for a in amts) if amts else "$0.00"}


@router.get("/today")
def today(c: AppContext = Depends(ctx)):
    return {"today": c.ledger.today.isoformat()}


@router.get("/accounts")
def accounts(declared_only: bool = False, c: AppContext = Depends(ctx)):
    return {"accounts": c.ledger.account_names(declared_only=declared_only)}


@router.get("/balances")
def balances(
    query: str = "",
    period: str | None = None,
    depth: int | None = Query(default=None, ge=1),
    in_base: bool = False,
    end: str | None = None,
    empty: bool = True,
    c: AppContext = Depends(ctx),
):
    """`empty` (default on) keeps declared accounts that hold nothing in the list, as zero rows."""
    p = c.ledger.resolve_period(period)
    rows = c.ledger.balances(query, period=p, in_base=in_base, depth=depth, end=end, empty=empty)
    return {"resolved_period": p, "rows": [{"account": a, **_amounts(am)} for a, am in rows]}


@router.get("/transactions")
def transactions(
    query: str = "",
    period: str | None = None,
    limit: int = Query(default=100, ge=1, le=5000),
    c: AppContext = Depends(ctx),
):
    p = c.ledger.resolve_period(period)
    txns = sorted(c.ledger.transactions(query, period=p), key=lambda t: (t.date, t.index), reverse=True)
    return {"resolved_period": p, "total": len(txns), "transactions": [t.to_dict() for t in txns[:limit]]}


@router.get("/prices/{commodity}")
def price(commodity: str, c: AppContext = Depends(ctx)):
    entry = c.ledger.latest_price_entry(commodity)
    if not entry:
        return {"commodity": commodity, "price": None, "date": None}
    return {"commodity": commodity, "price": entry[1], "date": entry[0]}


@router.post("/prices/BTC/refresh")
def refresh_price(c: AppContext = Depends(ctx)):
    return refresh_bitcoin_price(c)


class PostingIn(BaseModel):
    account: str
    amount: str = ""


class TransactionIn(BaseModel):
    date: str
    description: str
    postings: list[PostingIn] = Field(min_length=2)


@router.post("/transactions", status_code=201)
def add_transaction(body: TransactionIn, c: AppContext = Depends(ctx)):
    block, res = c.writer.append_transaction(
        body.date, body.description, [(p.account, p.amount) for p in body.postings]
    )
    return {"block": block, "files": res.files, "commit": res.commit}
