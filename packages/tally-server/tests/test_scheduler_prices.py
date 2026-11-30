"""Invoke the installed daily job against real books and hledger, without waiting for cron."""

import datetime as dt

import pytest
from tally_core.models import LedgerError
from tally_core.writer import Append
from tally_server.prices import COINBASE_SPOT_URL
from tally_server.sync.scheduler import install


def book(app, name, balance="1"):
    c = app.state.ctx.for_book(app.state.ctx.books.create(name)["id"])
    c.writer.commit(
        [
            Append("accounts.journal", "account assets:btc\n"),
            Append(
                "manual/btc.journal",
                f"2026-08-01 BTC deposit\n    assets:btc  {balance} BTC\n    equity:opening-balances\n",
            ),
        ]
    )
    return c


def job(app, monkeypatch, books):
    # Select only the books under test (the default fixture also holds BTC).
    selected = [app.state.ctx.books.lookup(c.book_id) for c in books]
    monkeypatch.setattr(app.state.ctx.books, "list", lambda: selected)
    app.state.ctx.settings.scheduler = "daily@06:30"
    install(app)
    return app.state.scheduler.get_job("daily-price").func


def quote(httpx_mock):
    httpx_mock.add_response(url=COINBASE_SPOT_URL, json={"data": {"amount": "80000.12", "currency": "USD"}})


def test_only_current_holdings_get_price_and_ledger_date(app, monkeypatch, httpx_mock):
    btc = book(app, "Holding")
    empty = book(app, "Empty", "0")
    drained = book(app, "Drained")
    drained.writer.append_transaction("2026-08-02", "Withdraw", [("assets:btc", "-1 BTC"), ("equity:unclassified", "")])
    future = book(app, "Future", "0")
    future.writer.append_transaction(
        "2026-08-19", "Future deposit", [("assets:btc", "1 BTC"), ("equity:unclassified", "")]
    )
    others = [empty, drained, future]
    before = {c.book_id: {p: p.read_bytes() for p in c.writer.directory.rglob("*.journal")} for c in others}
    observed = dt.datetime(2026, 8, 19, 1, tzinfo=dt.UTC)

    class Clock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return observed

    monkeypatch.setattr("tally_server.prices.dt.datetime", Clock)
    quote(httpx_mock)
    job(app, monkeypatch, [btc, *others])()
    text = (btc.writer.directory / "prices.journal").read_text()
    assert text.count("P 2026-08-18 BTC $80000.12") == 1
    assert observed.isoformat() in text
    for c in others:
        assert {p: p.read_bytes() for p in c.writer.directory.rglob("*.journal")} == before[c.book_id]


@pytest.mark.parametrize("failure", ["coinbase", "ledger", "filesystem"])
def test_failed_book_does_not_stop_next_book(app, monkeypatch, httpx_mock, caplog, failure):
    first, second = book(app, "First"), book(app, "Second", "-1")
    first.writer.commit([Append("prices.journal", "P 2026-08-01 BTC $70000\n")])
    before = (first.writer.directory / "prices.journal").read_bytes()
    if failure == "coinbase":
        httpx_mock.add_response(url=COINBASE_SPOT_URL, status_code=503)
    else:
        quote(httpx_mock)

        check = type(first.ledger).check

        def reject(ledger, *args, **kwargs):
            if ledger.journal == first.ledger.journal:
                raise PermissionError("read-only book") if failure == "filesystem" else LedgerError("rejected write")
            return check(ledger, *args, **kwargs)

        monkeypatch.setattr(type(first.ledger), "check", reject)
    quote(httpx_mock)
    job(app, monkeypatch, [first, second])()
    assert (first.writer.directory / "prices.journal").read_bytes() == before
    assert "P 2026-08-18 BTC $80000.12" in (second.writer.directory / "prices.journal").read_text()
    assert f"scheduled price {first.book_id} failed" in caplog.text
