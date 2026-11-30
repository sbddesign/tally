"""Real hledger valuation, quote failures, book isolation, and the issue #39 display."""

import datetime as dt
import re

import httpx
import pytest
from fastapi.testclient import TestClient
from tally_core.models import LedgerError
from tally_core.writer import Append
from tally_server.agents import AgentService
from tally_server.auth import Principal
from tally_server.prices import COINBASE_SPOT_URL, refresh_bitcoin_price


def quote(httpx_mock, amount="80000.12", **kwargs):
    httpx_mock.add_response(
        url=COINBASE_SPOT_URL, json={"data": {"base": "BTC", "currency": "USD", "amount": amount}}, **kwargs
    )


def bitcoin_book(app):
    book = app.state.ctx.books.create("Bitcoin test")
    c = app.state.ctx.for_book(book["id"])
    today = c.ledger.today.isoformat()
    c.writer.commit(
        [
            Append("accounts.journal", "account assets:btc\naccount assets:cash\n"),
            Append(
                "manual/bitcoin.journal",
                f"{today} Received\n    assets:btc  1 BTC\n    equity:opening-balances\n\n"
                f"{today} Balance check\n    assets:btc  0 BTC = 1 BTC\n",
            ),
        ]
    )
    return c


def test_refresh_values_bitcoin_and_preserves_transactions(app, client, httpx_mock):
    c = bitcoin_book(app)
    default_before = app.state.ctx.ledger.journal.read_bytes()
    transactions_before = c.ledger.transactions("")
    quote(httpx_mock)
    r = client.post(f"/v1/books/{c.book_id}/prices/BTC/refresh")
    assert r.status_code == 200
    assert r.json()["price"] == "80000.12"
    assert r.json()["source"] == "Coinbase"
    assert r.json()["files"] == ["prices.journal"]
    assert c.ledger.total("assets:btc") == 80000.12
    assert c.ledger.transactions("") == transactions_before
    assert app.state.ctx.ledger.journal.read_bytes() == default_before
    stored = (c.writer.directory / "prices.journal").read_text()
    assert "Coinbase BTC/USD spot, retrieved " in stored
    assert f"P {c.ledger.today.isoformat()} BTC $80000.12" in stored
    assert client.get(f"/v1/books/{c.book_id}/prices/BTC").json()["price"] == 80000.12
    assert "80000" not in str(httpx_mock.get_request().headers)
    assert "authorization" not in httpx_mock.get_request().headers


def test_single_file_refresh_and_same_day_latest(app, client, httpx_mock):
    placeholder = app.state.ctx.writer.directory / "prices.journal"
    before = placeholder.read_bytes()
    for price in ("90000.15", "91000.25"):
        quote(httpx_mock, price)
        r = client.post("/v1/books/default/prices/BTC/refresh")
        assert r.status_code == 200 and r.json()["files"] == ["main.journal"]
    assert app.state.ctx.ledger.latest_price("BTC") == 91000.25
    assert placeholder.read_bytes() == before


@pytest.mark.parametrize("utc_day_offset", [-1, 1])
def test_refresh_uses_ledger_day_when_utc_date_differs(app, client, httpx_mock, monkeypatch, utc_day_offset):
    # Keep real hledger on today's local date while the exchange retrieval clock is across midnight.
    local_day = dt.date.today()
    app.state.ctx.settings.today = local_day
    c = bitcoin_book(app)
    observed = dt.datetime.combine(local_day + dt.timedelta(days=utc_day_offset), dt.time(1), tzinfo=dt.UTC)

    class RetrievalClock(dt.datetime):
        @classmethod
        def now(cls, tz=None):
            return observed

    monkeypatch.setattr("tally_server.prices.dt.datetime", RetrievalClock)
    quote(httpx_mock)
    response = client.post(f"/v1/books/{c.book_id}/prices/BTC/refresh")
    assert response.status_code == 200
    assert response.json()["date"] == local_day.isoformat()
    assert response.json()["retrieved_at"] == observed.isoformat()
    stored = (c.writer.directory / "prices.journal").read_text()
    assert f"retrieved {observed.isoformat()}" in stored
    assert f"P {local_day.isoformat()} BTC $80000.12" in stored
    assert c.ledger.total("assets:btc") == 80000.12
    page = client.get(f"/b/{c.book_id}/accounts/assets:btc").text
    assert "$80,000.12 USD valuation" in page
    assert "USD value unavailable" not in page


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"data": None},
        {"data": []},
        {"data": {"currency": "EUR", "amount": "80000"}},
        {"data": {"base": "ETH", "currency": "USD", "amount": "80000"}},
        *[
            {"data": {"currency": "USD", "amount": x}}
            for x in ("NaN", "Infinity", "-1", "0", "1e999", "80000\nP 2000-01-01 BTC $1", 80000, True, "9" * 100)
        ],
    ],
)
def test_invalid_quote_does_not_change_journal(app, client, httpx_mock, payload):
    before = app.state.ctx.ledger.journal.read_bytes()
    httpx_mock.add_response(url=COINBASE_SPOT_URL, json=payload)
    r = client.post("/v1/books/default/prices/BTC/refresh")
    assert r.status_code == 502
    assert app.state.ctx.ledger.journal.read_bytes() == before


@pytest.mark.parametrize("failure", ["timeout", "rate-limit", "server", "html"])
def test_exchange_failures_preserve_saved_price(app, client, httpx_mock, failure):
    before = app.state.ctx.ledger.journal.read_bytes()
    if failure == "timeout":
        httpx_mock.add_exception(httpx.ReadTimeout("timeout"), url=COINBASE_SPOT_URL)
    elif failure == "html":
        httpx_mock.add_response(url=COINBASE_SPOT_URL, text="<html>unavailable</html>")
    else:
        httpx_mock.add_response(url=COINBASE_SPOT_URL, status_code=429 if failure == "rate-limit" else 503)
    r = client.post("/v1/books/default/prices/BTC/refresh")
    assert r.status_code == 502
    assert "saved price is unchanged" in r.text
    assert app.state.ctx.ledger.journal.read_bytes() == before


def test_validation_failure_rolls_back(app, httpx_mock, monkeypatch):
    c = bitcoin_book(app)
    before = (c.writer.directory / "prices.journal").read_bytes()
    quote(httpx_mock)

    def reject(*args, **kwargs):
        raise LedgerError("bad journal")

    monkeypatch.setattr(c.ledger, "check", reject)
    with pytest.raises(LedgerError):
        refresh_bitcoin_price(c)
    assert (c.writer.directory / "prices.journal").read_bytes() == before


def test_price_refresh_auth_and_book_selection(app, client, anon):
    assert anon.post("/v1/books/default/prices/BTC/refresh").status_code == 401
    assert client.post("/v1/books/missing/prices/BTC/refresh").status_code == 404
    bitcoin_book(app)
    assert client.post("/v1/prices/BTC/refresh").status_code == 409


def test_agent_credentials_and_cross_origin_cookies_cannot_refresh(app):
    _, raw = AgentService(app.state.ctx.db).create(Principal("operator", "Operator", "cookie-shared"), "Helper")
    agent = TestClient(app, headers={"Authorization": f"Bearer {raw}"})
    assert agent.post("/v1/books/default/prices/BTC/refresh").status_code == 403
    browser = TestClient(app)
    browser.cookies.set("tally_token", app.state.ctx.settings.token)
    assert (
        browser.post("/v1/books/default/prices/BTC/refresh", headers={"Origin": "https://evil.test"}).status_code == 401
    )


def test_unpriced_non_bitcoin_and_zero_balance(app, client):
    c = bitcoin_book(app)
    c.writer.append_transaction(
        dt.date.today().isoformat(), "Withdraw", [("assets:btc", "-1 BTC"), ("equity:opening-balances", "")]
    )
    page = client.get(f"/b/{c.book_id}/accounts/assets:btc").text
    assert '<span class="acct-balance-value">0.00000000 BTC</span>' in page
    assert "$0.00 USD valuation" in page
    c.writer.append_transaction(
        dt.date.today().isoformat(), "EUR deposit", [("assets:cash", "100 EUR"), ("equity:opening-balances", "")]
    )
    page = client.get(f"/b/{c.book_id}/accounts/assets:cash").text
    assert "USD value unavailable · no price for EUR" in page
    assert "Refresh Bitcoin price" not in page


def test_native_balance_and_expected_balance_ui(app, client, httpx_mock):
    c = bitcoin_book(app)
    url = f"/b/{c.book_id}/accounts/assets:btc"
    page = client.get(url)
    assert page.status_code == 200
    assert '<span class="acct-balance-value">1.00000000 BTC</span>' in page.text
    assert "USD value unavailable · no price for BTC" in page.text
    assert "Expected balance · no money moved" in page.text
    assert "0.00000000 BTC" not in page.text
    assert f'action="/b/{c.book_id}/prices/BTC/refresh"' in page.text
    t = next(t for t in c.ledger.transactions("") if t.is_balance_check)
    detail = client.get(f"/b/{c.book_id}/txn/{t.index}").text
    assert "0.00000000 BTC = 1.00000000 BTC" in detail
    assert "expected balance, no money moved" in detail
    fragment = client.get(url + "/transactions", headers={"HX-Request": "true"}).text
    assert "1.00000000 BTC" in fragment and "0.00000000 BTC" not in fragment
    quote(httpx_mock)
    r = client.post(f"/b/{c.book_id}/prices/BTC/refresh", data={"account_name": "assets:btc"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == url
    page = client.get(url).text
    assert "USD value unavailable" not in page
    assert "$80,000.12 USD valuation" in page
    assert "Saved price: $80,000.12 per BTC" in page


def test_mixed_currency_account_does_not_present_partial_total(app, client):
    c = bitcoin_book(app)
    c.writer.append_transaction(
        dt.date.today().isoformat(), "USD deposit", [("assets:cash", "$500"), ("equity:opening-balances", "")]
    )
    page = client.get(f"/b/{c.book_id}/accounts/assets").text
    header = re.search(r'<div class="acct-balance">(.*?)</div>', page, re.S).group(1)
    assert "USD value unavailable" in header
    assert "$500.00" not in header
    assert '<span class="acct-balance-value">1.00000000 BTC</span>' not in header
    assert '<span class="acct-balance-native">1.00000000 BTC</span>' in header


@pytest.mark.parametrize("cash_account", ["assets:cash", "assets:btc"])
def test_priced_mixed_currency_account_has_usd_headline(app, client, httpx_mock, cash_account):
    c = bitcoin_book(app)
    c.writer.append_transaction(
        c.ledger.today.isoformat(), "USD deposit", [(cash_account, "$500"), ("equity:opening-balances", "")]
    )
    quote(httpx_mock)
    assert client.post(f"/v1/books/{c.book_id}/prices/BTC/refresh").status_code == 200
    account = "assets" if cash_account == "assets:cash" else "assets:btc"
    page = client.get(f"/b/{c.book_id}/accounts/{account}").text
    header = re.search(r'<div class="acct-balance">(.*?)</div>', page, re.S).group(1)
    assert '<span class="acct-balance-value">$80,500.12 USD valuation</span>' in header
    assert '<span class="acct-balance-native">1.00000000 BTC</span>' in header
    assert header.index("$80,500.12") < header.index("1.00000000 BTC")
    assert "USD value unavailable" not in header


def test_htmx_success_and_failure(app, client, httpx_mock):
    quote(httpx_mock)
    r = client.post("/b/default/prices/BTC/refresh", headers={"HX-Request": "true"})
    assert r.status_code == 200 and r.headers["HX-Refresh"] == "true"
    httpx_mock.add_response(url=COINBASE_SPOT_URL, status_code=503)
    r = client.post("/b/default/prices/BTC/refresh", headers={"HX-Request": "true"})
    assert r.status_code == 200 and 'role="alert"' in r.text
    assert "saved price is unchanged" in r.text


def test_the_coinbase_fetch_does_not_hold_the_journal_lock(app, monkeypatch):
    """#181: readers wait for the journal lock, so a 10 s network fetch must happen outside it."""
    import threading
    from decimal import Decimal

    from tally_core.journal_lock import journal_lock

    c = bitcoin_book(app)
    fetching, release = threading.Event(), threading.Event()

    def slow_fetch():
        fetching.set()
        assert release.wait(5)
        return Decimal("80000.12")

    monkeypatch.setattr("tally_server.prices.fetch_bitcoin_price", slow_fetch)
    results = []
    worker = threading.Thread(target=lambda: results.append(refresh_bitcoin_price(c)))
    worker.start()
    try:
        assert fetching.wait(5)
        done = threading.Event()

        def write_meanwhile():
            with journal_lock(c.ledger.journal_dir, exclusive=True):
                done.set()

        other = threading.Thread(target=write_meanwhile)
        other.start()
        assert done.wait(2), "the journal lock was held during the price fetch"
        other.join(5)
    finally:
        release.set()
        worker.join(5)
    assert results and results[0]["price"] == "80000.12"
