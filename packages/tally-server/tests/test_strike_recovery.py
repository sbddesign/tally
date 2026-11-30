# ruff: noqa: F811
import json
from decimal import Decimal

import httpx
import pytest
from tally_core import editing
from tally_core.models import LedgerError
from tally_server.accounts import add_accounts
from tally_server.auth import Principal
from tally_server.operational_tools import OperationalTools
from tally_server.sync import journal_delta as jd
from tally_server.sync.journal_delta import ledger_balance
from tally_server.sync.strike_recovery import recover
from test_sync_strike import app, strike, svc  # noqa: F401


def setup(app, svc):
    svc.run("strike")
    add_accounts(app.state.ctx, ["assets:strike:cash", "assets:strike:bitcoin"])
    svc.set_link("strike", "usd", ledger_account="assets:strike:cash")
    svc.set_link("strike", "btc", ledger_account="assets:strike:bitcoin")
    return svc.run("strike")


def journal(app):
    return {p: p.read_bytes() for p in app.state.ctx.ledger.journal_dir.rglob("*.journal")}


ITEMS = [{"ext_id": "strike:deposit:dep-3", "settlement_date": "2026-01-15"}]


def test_recover_native_deposit_preserves_balance_and_future_sync(app, svc, strike):
    initial = setup(app, svc)
    c = app.state.ctx
    revision = editing.snapshot(c.ledger)[1]
    result = recover(svc, "strike", "usd", ITEMS, revision)
    assert result["applied"] == ["strike:deposit:dep-3"]
    assert result["opening_reconciled"] and result["revision"] != revision
    assert ledger_balance(c.ledger, "assets:strike:cash", "USD") == Decimal("160.25")
    assert ledger_balance(c.ledger, "assets:strike:bitcoin", "BTC") == Decimal("0.05210001")
    txns = editing.raw_transactions(c.ledger)
    entry = editing.select_transaction(txns, ext_id="strike:deposit:dep-3")
    assert entry["tdate"] == "2026-01-15"
    opening = editing.select_transaction(txns, ext_id="strike:opening:usd")
    assert opening["tdate"] == "2026-01-14"
    before_retry = journal(app)
    retry = recover(svc, "strike", "usd", ITEMS, result["revision"])
    assert retry["applied"] == [] and retry["skipped_already_present"] == result["applied"]
    assert journal(app) == before_retry
    # Delete only rebuildable dedup state: journal native IDs must recover it before delta planning.
    svc.db.execute("DELETE FROM imported_txns WHERE ext_txn_id='strike:deposit:dep-3'")
    original_handler = strike.handler

    def with_recovered_event(req):
        response = original_handler(req)
        if req.url.path == "/v1/events":
            payload = response.json()
            payload["items"].append(
                {
                    "id": "event-recovered",
                    "eventType": "deposit.updated",
                    "data": {"entityId": "dep-3"},
                    "created": "2026-01-15T00:00:00Z",
                }
            )
            payload["count"] += 1
            return httpx.Response(200, json=payload)
        return response

    strike.handler = with_recovered_event
    after = svc.run("strike")
    assert after["status"] == "done" and after["txns_new"] == 0
    assert after["warning_groups"][0]["resolved_count"] == 1 and not after["warnings"]
    assert initial["warning_groups"][0]["count"] == 1
    assert (
        sum(
            any(k == "ext_id" and v == "strike:deposit:dep-3" for k, v in t["ttags"])
            for t in editing.raw_transactions(c.ledger)
        )
        == 1
    )


@pytest.mark.parametrize(
    "items",
    [
        [{"ext_id": "strike:deposit:absent", "settlement_date": "2026-01-15"}],
        [{"ext_id": "strike:deposit:dep-2", "settlement_date": "2026-01-15"}],
        [{"ext_id": "strike:deposit:dep-3", "settlement_date": "2027-01-15"}],
        [{"ext_id": "strike:payment:dep-3", "settlement_date": "2026-01-15"}],
        ITEMS * 2,
        [{**ITEMS[0], "amount": "1000"}],
    ],
)
def test_recovery_refusals_leave_book_unchanged(app, svc, items):
    setup(app, svc)
    before = journal(app)
    with pytest.raises((ValueError, LedgerError)):
        recover(svc, "strike", "usd", items, editing.snapshot(app.state.ctx.ledger)[1])
    assert journal(app) == before


def test_recovery_rolls_back_opening_and_import_together(app, svc, monkeypatch):
    setup(app, svc)
    before = journal(app)
    original = app.state.ctx.ledger.check

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        raise LedgerError("synthetic late validation failure")

    monkeypatch.setattr(app.state.ctx.ledger, "check", fail)
    with pytest.raises(LedgerError, match="synthetic late"):
        recover(svc, "strike", "usd", ITEMS, editing.snapshot(app.state.ctx.ledger)[1])
    assert journal(app) == before
    assert not svc.db.one("SELECT 1 FROM imported_txns WHERE ext_txn_id='strike:deposit:dep-3'")


def test_wrong_book_scope_and_stale_revision_never_fetch(app, svc, strike):
    setup(app, svc)
    before = journal(app)
    calls = len(strike.calls)
    with pytest.raises(LedgerError, match="book changed"):
        recover(svc, "strike", "usd", ITEMS, "stale")
    assert len(strike.calls) == calls
    other = app.state.ctx.books.create("Other")
    before = journal(app)
    tools = OperationalTools(
        app.state.ctx.for_book(other["id"]), Principal("agent", "Scoped", "bearer-agent", book_scope=(other["id"],))
    )
    result = tools.recover_strike_deposits("strike", "usd", ITEMS, editing.snapshot(app.state.ctx.ledger)[1])
    assert result.startswith("ERROR") and "No mapped Strike account" in result
    assert len(strike.calls) == calls and journal(app) == before


def test_retry_conflicting_date_does_not_adjust_opening_again(app, svc):
    setup(app, svc)
    c = app.state.ctx
    result = recover(svc, "strike", "usd", ITEMS, editing.snapshot(c.ledger)[1])
    before = journal(app)
    tools = OperationalTools(c)
    failed = tools.recover_strike_deposits(
        "strike", "usd", [{**ITEMS[0], "settlement_date": "2026-02-15"}], result["revision"]
    )
    assert failed.startswith("ERROR") and "differs" in failed
    assert journal(app) == before
    shown = json.loads(c.tools.inspect_transactions(query="strike:deposit:dep-3"))
    assert shown["returned"] == 1


def test_native_import_id_is_recovered_before_sync_and_apply_refuses_collision(app, svc, strike):
    svc.run("strike")
    c = app.state.ctx
    add_accounts(c, ["assets:strike:cash", "assets:strike:bitcoin"])
    svc.set_link("strike", "usd", ledger_account="assets:strike:cash")
    svc.set_link("strike", "btc", ledger_account="assets:strike:bitcoin")
    snapshot = strike.connector().fetch()
    links = {link["external_id"]: link for link in svc.links("strike")}
    planned = jd.build_delta("strike", snapshot, links, set(), c.ledger, run_id=None)
    result = c.tools.import_transaction(
        "2026-08-12",
        "Bank deposit",
        [
            {"account": "assets:strike:cash", "amount": "500", "currency": "USD"},
            {"account": "equity:unclassified", "amount": "-500", "currency": "USD"},
        ],
        "strike:deposit:dep-1",
    )
    assert not result.startswith("ERROR")
    assert not svc.db.one("SELECT 1 FROM imported_txns WHERE ext_txn_id='strike:deposit:dep-1'")
    before = journal(app)
    with pytest.raises(LedgerError, match="imported while sync was planning"):
        svc._apply("strike", 0, snapshot, planned, [], None)
    assert journal(app) == before
    run = svc.run("strike")
    assert run["status"] == "done" and run["txns_skipped"] == 1
    assert svc.db.one("SELECT 1 FROM imported_txns WHERE ext_txn_id='strike:deposit:dep-1'")
    assert len([t for t in editing.raw_transactions(c.ledger) if ["ext_id", "strike:deposit:dep-1"] in t["ttags"]]) == 1


def test_post_commit_index_failure_reports_the_committed_result(app, svc, monkeypatch):
    setup(app, svc)
    c = app.state.ctx
    original = svc._recover_book

    def broken(*args, **kwargs):
        raise RuntimeError("synthetic index rebuild failure")

    monkeypatch.setattr(svc, "_recover_book", broken)
    result = recover(svc, "strike", "usd", ITEMS, editing.snapshot(c.ledger)[1])
    assert result["applied"] == [ITEMS[0]["ext_id"]]
    assert result["index_rebuild_pending"] and "in the journal" in result["warning"]
    assert ledger_balance(c.ledger, "assets:strike:cash", "USD") == Decimal("160.25")
    assert editing.select_transaction(editing.raw_transactions(c.ledger), ext_id=ITEMS[0]["ext_id"])
    monkeypatch.setattr(svc, "_recover_book", original)
    assert svc.run("strike")["status"] == "done"
    retry = recover(svc, "strike", "usd", ITEMS, editing.snapshot(c.ledger)[1])
    assert not retry["applied"] and not retry["index_rebuild_pending"]


def test_recovery_refuses_while_strike_reports_no_balance(app, svc, strike, monkeypatch):
    setup(app, svc)
    original = strike.handler

    def handler(req):
        response = original(req)
        if req.url.path == "/v1/balances":
            return httpx.Response(200, json=[b for b in response.json() if b["currency"] != "USD"])
        return response

    monkeypatch.setattr(strike, "handler", handler)
    svc.run("strike")
    before = journal(app)
    with pytest.raises(ValueError, match="reported no balance"):
        recover(svc, "strike", "usd", ITEMS, editing.snapshot(app.state.ctx.ledger)[1])
    assert journal(app) == before
