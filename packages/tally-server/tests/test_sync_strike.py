"""End-to-end: Strike fixtures -> sync engine -> a BTC-aware multi-file journal."""

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from tally_connectors.strike.client import StrikeClient
from tally_connectors.strike.connector import StrikeConnector
from tally_server.accounts import add_accounts
from tally_server.app import create_app
from tally_server.settings import Settings
from tally_server.sync.journal_delta import ledger_balance

FIXTURES = Path(__file__).resolve().parents[2] / "tally-connectors" / "tests" / "fixtures"
TOKEN = "t"
TODAY = dt.date(2026, 8, 24)
ROUTES = {
    "/v1/balances": "strike_balances.json",
    "/v1/deposits": "strike_deposits.json",
    "/v1/payouts": "strike_payouts.json",
    "/v1/receive-requests/receives": "strike_receives.json",
    "/v1/invoices": "strike_invoices.json",
    "/v1/events": "strike_events.json",
    "/v1/payments/pay-1": "strike_payment.json",
    "/v1/currency-exchange-quotes/q-1": "strike_exchange_quote.json",
}


class FakeStrike:
    def __init__(self):
        self.calls = []

    def handler(self, req: httpx.Request):
        self.calls.append(req.url.path)
        name = ROUTES.get(req.url.path)
        if name is None:
            return httpx.Response(404, text="not found")
        return httpx.Response(200, json=json.loads((FIXTURES / name).read_text()))

    def connector(self):
        client = StrikeClient("sk-test", http=httpx.Client(transport=httpx.MockTransport(self.handler)))
        return StrikeConnector("strike", "unused", client=client)


@pytest.fixture
def strike():
    return FakeStrike()


@pytest.fixture
def app(tmp_path, strike):
    s = Settings(
        token=TOKEN,
        journal_dir=tmp_path / "journal",
        git_commit=False,
        db_path=":memory:",
        secrets_dir=tmp_path / "secrets",
        dist_dir=tmp_path / "dist",
        scheduler="off",
        today=TODAY,
    )
    app = create_app(s)
    svc = app.state.ctx.sync
    svc.register("strike", display_name="Strike", connector_id="strike", secret="sk-test")
    svc.factories["strike"] = strike.connector
    return app


@pytest.fixture
def svc(app):
    return app.state.ctx.sync


def test_discovery_finds_one_account_per_currency(app, svc, strike):
    run = svc.run("strike")
    assert run["status"] == "done" and run["txns_new"] == 0
    assert strike.calls == ["/v1/balances"]  # no mapped accounts -> balances only
    links = svc.links("strike")
    assert sorted(link["external_id"] for link in links) == ["btc", "usd"]
    assert {link["external"]["institution"] for link in links} == {"Strike"}


def test_strike_sync_writes_usd_and_btc(app, svc, strike):
    ledger = app.state.ctx.ledger
    svc.run("strike")
    add_accounts(app.state.ctx, ["assets:strike:cash", "assets:strike:bitcoin"])
    svc.set_link("strike", "usd", ledger_account="assets:strike:cash")
    svc.set_link("strike", "btc", ledger_account="assets:strike:bitcoin")
    run = svc.run("strike")
    assert run["status"] == "done", run
    assert run["txns_new"] == 8  # 4 USD + 4 BTC; the pending deposit stays staged
    assert run["error"] is None and len(run["warnings"]) == 1
    assert run["warning_groups"][0]["items"][0]["id"] == "dep-3"

    jd = ledger.journal_dir
    july = (jd / "imports/strike/2026-07.journal").read_text()
    assert "$-201.50" in july  # payout amount + EXCLUSIVE fee (nested fee.feePolicy)
    assert "$-62.26" in july  # USD opening seed (160.25 - 222.51); absorbs the dateless dep-3
    aug = (jd / "imports/strike/2026-08.journal").read_text()
    assert "ext_id:strike:deposit:dep-1" in aug and "$500.00" in aug  # dated by its deposit.updated event
    assert "0.00021000 BTC" in aug and "-0.00050120 BTC" in aug  # satoshis survive the writer
    assert "0.00086500 BTC" in aug and "$-100.99" in aug  # both legs of the bitcoin buy
    assert "0.04152621 BTC" in aug  # BTC opening balance seed
    assert "deposit:dep-2" not in july + aug  # pending never written
    assert "deposit:dep-3" not in july + aug

    assertions = (jd / "imports/strike/assertions.journal").read_text()
    assert "= $160.25" in assertions and "= 0.05210001 BTC" in assertions
    assert ledger_balance(ledger, "assets:strike:cash", "USD") == Decimal("160.25")
    assert ledger_balance(ledger, "assets:strike:bitcoin", "BTC") == Decimal("0.05210001")
    ledger.check()
    acc = {s["external_id"]: s for s in run["accounts"]["accounts"]}
    assert acc["usd"]["reconciled"] is True and acc["btc"]["reconciled"] is True
    assert acc["btc"]["currency"] == "BTC"

    # rerun: nothing new, journal untouched
    before = {p: p.read_text() for p in jd.rglob("*.journal")}
    run2 = svc.run("strike")
    assert run2["txns_new"] == 0 and run2["txns_skipped"] == 8
    after = {p: p.read_text() for p in jd.rglob("*.journal")}
    assert {k: v for k, v in after.items() if "assertions" not in str(k)} == {
        k: v for k, v in before.items() if "assertions" not in str(k)
    }


def test_refresh_tool_reports_btc_in_btc(app, svc, strike):
    svc.run("strike")
    add_accounts(app.state.ctx, ["assets:strike:bitcoin"])
    svc.set_link("strike", "btc", ledger_account="assets:strike:bitcoin")
    out = app.state.ctx.tools.refresh_account("bitcoin")
    assert "Strike balance 0.05210001 BTC" in out and "bank" not in out.lower()
    assert "ledger matches Strike" in out


def test_incomplete_strike_pages_never_seed_a_partial_opening(app, svc, strike, monkeypatch):
    svc.run("strike")
    add_accounts(app.state.ctx, ["assets:strike:cash"])
    svc.set_link("strike", "usd", ledger_account="assets:strike:cash")
    original = strike.handler

    def incomplete(req):
        if req.url.path == "/v1/payouts":
            return httpx.Response(200, json={"items": [], "count": 4, "isCountUnknown": False})
        return original(req)

    monkeypatch.setattr(strike, "handler", incomplete)
    before = {p: p.read_bytes() for p in app.state.ctx.ledger.journal_dir.rglob("*.journal")}
    run = svc.run("strike")
    assert run["status"] == "failed", run
    assert "partial history" in run["error"]
    assert {p: p.read_bytes() for p in app.state.ctx.ledger.journal_dir.rglob("*.journal")} == before


# ------------------------------------------------------------ a currency left out of /v1/balances (#236)
class Clock(dt.datetime):
    current = dt.datetime(2026, 11, 4, tzinfo=dt.UTC)

    @classmethod
    def now(cls, tz=None):
        return cls.current


@pytest.fixture
def clock(monkeypatch):
    monkeypatch.setattr(Clock, "current", dt.datetime(2026, 11, 4, tzinfo=dt.UTC))
    fake = SimpleNamespace(datetime=Clock, date=dt.date, timedelta=dt.timedelta, UTC=dt.UTC)
    monkeypatch.setattr("tally_connectors.strike.connector.dt", fake)
    return Clock


def omit_usd(strike, monkeypatch):
    original = FakeStrike.handler

    def handler(req):
        response = original(strike, req)
        if req.url.path == "/v1/balances":
            return httpx.Response(200, json=[b for b in response.json() if b["currency"] != "USD"])
        return response

    monkeypatch.setattr(strike, "handler", handler)


def usd_summary(run):
    return next(s for s in run["accounts"]["accounts"] if s["external_id"] == "usd")


def usd_state(svc):
    return svc.db.one("SELECT * FROM account_state WHERE connector_id='strike' AND external_id='usd'")


def usd_link(svc):
    return next(link for link in svc.links("strike") if link["external_id"] == "usd")


def link_usd(app, svc, **options):
    svc.run("strike")
    add_accounts(app.state.ctx, ["assets:strike:cash", "income:unrealized"])
    svc.set_link("strike", "usd", ledger_account="assets:strike:cash", **options)


def test_an_omitted_currency_is_an_unknown_balance_not_a_zero(strike, clock, monkeypatch):
    omit_usd(strike, monkeypatch)
    usd = next(a for a in strike.connector().fetch().accounts if a.currency == "USD")
    assert usd.transactions and not usd.balance_reported and not usd.balance_date_reported
    assert usd.summary()["balance"] is None


def test_an_omitted_currency_books_no_valuation_and_is_not_reconciled(app, svc, strike, clock, monkeypatch):
    ledger = app.state.ctx.ledger
    link_usd(app, svc, valuation_account="income:unrealized")
    first = svc.run("strike")
    assert ledger_balance(ledger, "assets:strike:cash", "USD") == Decimal("160.25"), first
    assert usd_link(svc)["last_check_matches_report"]
    asserted = usd_state(svc)["last_asserted_date"]

    omit_usd(strike, monkeypatch)
    clock.current = dt.datetime(2026, 11, 5, tzinfo=dt.UTC)
    run = svc.run("strike")

    assert run["status"] == "done", run
    assert ledger_balance(ledger, "assets:strike:cash", "USD") == Decimal("160.25")
    assert "strike:valuation:usd:2026-11-05" not in "".join(p.read_text() for p in ledger.journal_dir.rglob("*.journal"))
    summary = usd_summary(run)
    assert not summary.get("reconciled") and summary["balance_unreported"] and summary["balance"] is None
    assert "delta" not in summary and summary["valuations"] == 0
    assert [g["title"] for g in run["warning_groups"]].count("Balance not reported") == 1
    # The last real figure stays on record with its own date, is still asserted, and no zero replaces it.
    state = usd_state(svc)
    assert Decimal(state["last_balance"]) == Decimal("160.25") and state["last_balance_date"] == "2026-11-04"
    assert state["last_asserted_date"] == asserted and state["balance_unreported"] == 1
    assert "2026-11-04" in (ledger.journal_dir / "imports/strike/assertions.journal").read_text()
    link = usd_link(svc)
    assert link["balance_unreported"] and not link["last_check_matches_report"]
    _, warnings, _ = svc.balance_mismatches()
    assert any("reported no balance" in w for w in warnings)


def test_an_omitted_currency_seeds_no_opening_and_the_difference_shows_when_it_returns(
    app, svc, strike, clock, monkeypatch
):
    ledger = app.state.ctx.ledger
    # USD is first seen through its rows, on a full fetch for BTC, so no USD balance has ever been reported.
    omit_usd(strike, monkeypatch)
    svc.run("strike")
    add_accounts(app.state.ctx, ["assets:strike:bitcoin", "assets:strike:cash"])
    svc.set_link("strike", "btc", ledger_account="assets:strike:bitcoin")
    svc.run("strike")
    svc.set_link("strike", "usd", ledger_account="assets:strike:cash")
    run = svc.run("strike")

    assert run["status"] == "done", run
    assert usd_summary(run)["opening"] is None
    assert ledger_balance(ledger, "assets:strike:cash", "USD") == Decimal("222.51")  # the rows, nothing to offset them
    state = usd_state(svc)
    assert state["last_balance"] is None and state["balance_unreported"] == 1
    assert "assets:strike:cash" not in (ledger.journal_dir / "imports/strike/assertions.journal").read_text()
    assert any("reported no balance" in w for w in svc.balance_mismatches()[1])
    out = svc.refresh_by_account("assets:strike:cash")
    assert "balance not checked because Strike reported no balance" in out and "Strike balance" not in out

    monkeypatch.setattr(strike, "handler", lambda req: FakeStrike.handler(strike, req))
    run = svc.run("strike")
    summary = usd_summary(run)
    assert summary["reconciled"] is False and Decimal(summary["delta"]) == Decimal("-62.26")
    assert usd_state(svc)["balance_unreported"] == 0


def test_an_omitted_currency_clears_once_reported_again(app, svc, strike, clock, monkeypatch):
    link_usd(app, svc)
    svc.run("strike")
    omit_usd(strike, monkeypatch)
    svc.run("strike")
    monkeypatch.setattr(strike, "handler", lambda req: FakeStrike.handler(strike, req))
    clock.current = dt.datetime(2026, 11, 5, tzinfo=dt.UTC)
    run = svc.run("strike")
    assert usd_summary(run)["reconciled"] is True
    assert usd_state(svc)["balance_unreported"] == 0 and usd_link(svc)["last_check_matches_report"]
    assert not any("reported no balance" in w for w in svc.balance_mismatches()[1])


def test_an_omitted_currency_shows_no_difference_with_checking_off(app, svc, strike, clock, monkeypatch):
    link_usd(app, svc, assert_balance=False)
    omit_usd(strike, monkeypatch)
    summary = usd_summary(svc.run("strike"))
    assert summary["balance_check_off"] and "delta" not in summary
    assert usd_state(svc)["delta"] is None


def test_pages_say_an_omitted_balance_was_not_reported(app, svc, strike, clock, monkeypatch):
    link_usd(app, svc)
    svc.run("strike")
    omit_usd(strike, monkeypatch)
    run = svc.run("strike")
    web = TestClient(app)
    web.cookies.set("tally_token", TOKEN)
    page = web.get("/b/default/connectors")
    assert page.status_code == 200 and "balance not reported" in page.text
    status = web.get(f"/b/default/sync/runs/{run['id']}/status")
    assert status.status_code == 200 and "transactions but no balance" in status.text
