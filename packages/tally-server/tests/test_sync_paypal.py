"""PayPal recorded fixtures -> journal, with the shared bank-transfer matcher."""

import copy
import datetime as dt
import json
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from tally_core.writer import Replace
from tally_server.app import create_app
from tally_server.settings import Settings
from tally_server.sync.journal_delta import ledger_balance, money

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tally-connectors" / "tests"))
from test_paypal import FakePayPal  # noqa: E402


@pytest.fixture
def app(tmp_path):
    app = create_app(
        Settings(
            token="t",
            journal_dir=tmp_path / "journal",
            git_commit=False,
            db_path=":memory:",
            secrets_dir=tmp_path / "secrets",
            dist_dir=tmp_path / "dist",
            scheduler="off",
            today=dt.date(2026, 10, 10),
        )
    )
    svc = app.state.ctx.sync
    app.state.fake_paypal = FakePayPal()
    svc.register(
        "paypal",
        display_name="PayPal",
        connector_id="paypal-shop",
        secret="synthetic-secret",
        config={"client_id": "synthetic-client", "mode": "sandbox"},
    )
    svc.factories["paypal-shop"] = app.state.fake_paypal.connector
    return app


def amount(app, account, currency):
    return ledger_balance(app.state.ctx.ledger, account, currency)


def test_paypal_three_decimal_currency_is_not_rounded_to_cents():
    assert money(Decimal("1.234"), "TND") == "1.234 TND"


def link_both(app):
    svc = app.state.ctx.sync
    assert svc.run("paypal-shop")["status"] == "done"
    tools = app.state.ctx.tools
    tools.add_account("assets:paypal:usd")
    tools.add_account("assets:paypal:eur")
    tools.add_account("equity:conversion:paypal:paypal-shop")  # an existing plain declaration is upgraded to type V
    svc.set_link("paypal-shop", "balance:usd", ledger_account="assets:paypal:usd", history_start="2026-10-01")
    svc.set_link("paypal-shop", "balance:eur", ledger_account="assets:paypal:eur", history_start="2026-10-01")
    return svc


def test_paypal_imports_each_currency_and_matches_bank_deposit(app):
    svc = link_both(app)
    tools = app.state.ctx.tools
    run = svc.run("paypal-shop")
    assert run["status"] == "done", run
    assert amount(app, "assets:paypal:usd", "USD") == Decimal("18.21")
    assert amount(app, "assets:paypal:eur", "EUR") == Decimal("52.00")
    assert amount(app, "expenses:fees:paypal", "USD") == Decimal("11.79")
    assert amount(app, "expenses:fees:paypal", "EUR") == Decimal("3.00")
    assert amount(app, "assets:transfers:paypal-shop", "USD") == Decimal("100.00")
    assert not tools.check_book().startswith("ERROR")
    journal = "\n".join(
        p.read_text() for p in (app.state.ctx.ledger.journal_dir / "imports" / "paypal-shop").glob("*.journal")
    )
    assert "ext_id:paypal-shop:PAYPALUSD00000001:fee" in journal
    assert "ext_id:paypal-shop:PAYPALUSD00000002:fee" in journal
    sale = next(
        t for t in app.state.ctx.ledger.transactions() if t.tags.get("ext_id") == "paypal-shop:PAYPALUSD00000001"
    )
    assert "forged" not in sale.tags
    assert "type: V" in (app.state.ctx.ledger.journal_dir / "accounts.journal").read_text()
    assert "equity:conversion:paypal:paypal-shop    ; type: V" in app.state.ctx.ledger.run("accounts", "--types")
    assert svc.run("paypal-shop")["txns_new"] == 0
    assert svc._window("paypal-shop", None)[0].start == dt.date(2026, 9, 7)

    tools.add_account("assets:bank:checking")
    assert not tools.add_transaction(
        "2026-10-08", "PAYPAL TRANSFER", "100", "equity:unclassified", "assets:bank:checking"
    ).startswith("ERROR")
    matched = svc.run("paypal-shop")
    assert [g for g in matched["warning_groups"] if g["code"] == "transfer_match"]
    inspected = json.loads(tools.inspect_transactions("PAYPAL TRANSFER"))
    entry = inspected["transactions"][0]
    assert not tools.categorize_transaction(
        entry["transaction_id"], inspected["revision"], "equity:unclassified", "assets:transfers:paypal-shop"
    ).startswith("ERROR")
    assert amount(app, "assets:transfers:paypal-shop", "USD") == Decimal("0")
    assert amount(app, "assets:bank:checking", "USD") == Decimal("100")
    assert not [g for g in svc.run("paypal-shop")["warning_groups"] if g["code"] == "transfer_match" and g["count"]]


def test_pending_status_can_settle_but_immutable_change_fails_closed(app):
    svc = link_both(app)
    fake = app.state.fake_paypal
    assert svc.run("paypal-shop")["status"] == "done"
    row = copy.deepcopy(fake.rows[0])
    row["transaction_info"].update(
        transaction_id="PAYPAL_PENDING_1",
        transaction_initiation_date="2026-10-09T12:00:00Z",
        transaction_status="P",
        transaction_amount={"currency_code": "USD", "value": "10.00"},
        fee_amount={"currency_code": "USD", "value": "-1.00"},
    )
    fake.rows.append(row)
    pending = svc.run("paypal-shop")
    assert pending["status"] == "done" and pending["txns_new"] == 0
    assert pending["accounts"]["accounts"][0]["pending"] == 2
    assert (
        svc.db.one("SELECT COUNT(*) AS n FROM staged_txns WHERE connector_id='paypal-shop' AND state='pending'")["n"]
        == 2
    )
    assert amount(app, "assets:paypal:usd", "USD") == Decimal("18.21")
    row = row["transaction_info"]
    row["transaction_status"] = "S"
    fake.balances["balances"][0]["total_balance"]["value"] = "27.21"
    settled = svc.run("paypal-shop")
    assert settled["status"] == "done" and settled["txns_new"] == 2
    assert amount(app, "assets:paypal:usd", "USD") == Decimal("27.21")
    row["transaction_amount"]["value"] = "11.00"
    changed = svc.run("paypal-shop")
    assert changed["status"] == "failed"
    assert "immutable amount" in changed["error"]
    assert amount(app, "assets:paypal:usd", "USD") == Decimal("27.21")


def test_seen_reversal_warns_and_unimported_denial_clears_pending(app):
    svc = link_both(app)
    assert svc.run("paypal-shop")["status"] == "done"
    fake = app.state.fake_paypal
    sale = fake.rows[0]["transaction_info"]
    sale["transaction_status"] = "V"
    changed = svc.run("paypal-shop")
    assert changed["status"] == "done" and changed["txns_new"] == 0
    assert any("marked the imported row V" in warning for warning in changed["warnings"])
    assert amount(app, "assets:paypal:usd", "USD") == Decimal("18.21")

    new_denial = copy.deepcopy(fake.rows[0])
    new_denial["transaction_info"].update(transaction_id="DENIED_ID_1", transaction_status="P")
    fake.rows.append(new_denial)
    pending = svc.run("paypal-shop")
    assert pending["status"] == "done" and pending["txns_new"] == 0
    assert svc.db.one("SELECT COUNT(*) AS n FROM staged_txns WHERE txn_id='DENIED_ID_1'")["n"] == 1
    new_denial["transaction_info"]["transaction_status"] = "D"
    denied = svc.run("paypal-shop")
    assert denied["status"] == "done" and denied["txns_new"] == 0
    assert any("denied an unimported row" in warning for warning in denied["warnings"])
    assert svc.db.one("SELECT COUNT(*) AS n FROM staged_txns WHERE txn_id='DENIED_ID_1'")["n"] == 0
    assert amount(app, "assets:paypal:usd", "USD") == Decimal("18.21")
    fake.rows.pop()

    # A legacy importer that booked P must not silently keep that money if it is later denied.
    journal = app.state.ctx.ledger.journal_dir / "imports" / "paypal-shop" / "2026-10.journal"
    original = journal.read_text()
    with app.state.ctx.writer.batch("test: legacy pending import") as batch:
        batch.apply(
            [
                Replace(
                    str(journal.relative_to(app.state.ctx.ledger.journal_dir)),
                    original.replace("paypal_status:S", "paypal_status:P", 1),
                )
            ]
        )
    sale["transaction_status"] = "D"
    legacy_denial = svc.run("paypal-shop")
    assert legacy_denial["status"] == "failed" and "imported pending" in legacy_denial["error"]

    sale["transaction_status"] = "S"
    unknown_reversal = copy.deepcopy(fake.rows[0])
    unknown_reversal["transaction_info"].update(transaction_id="UNKNOWN_V_1", transaction_status="V")
    fake.rows.append(unknown_reversal)
    reversed_run = svc.run("paypal-shop")
    assert reversed_run["status"] == "failed" and "reversed PayPal row was never imported" in reversed_run["error"]
    svc.set_link("paypal-shop", "balance:usd", ledger_account="assets:paypal:usd", history_start="2026-10-03")
    assert svc.run("paypal-shop")["status"] == "done"


def test_one_linked_currency_still_reconciles_and_leaves_fx_bridge_visible(app):
    svc = app.state.ctx.sync
    assert svc.run("paypal-shop")["status"] == "done"
    app.state.ctx.tools.add_account("assets:paypal:usd")
    svc.set_link("paypal-shop", "balance:usd", ledger_account="assets:paypal:usd", history_start="2026-10-01")
    run = svc.run("paypal-shop")
    assert run["status"] == "done" and run["accounts"]["accounts"][0]["reconciled"] is True
    assert amount(app, "assets:paypal:usd", "USD") == Decimal("18.21")
    assert amount(app, "equity:conversion:paypal:paypal-shop", "USD") == Decimal("-50.00")
    assert not app.state.ctx.tools.check_book().startswith("ERROR")


def test_reversed_withdrawal_closes_the_shared_clearing_account(app):
    svc = link_both(app)
    assert svc.run("paypal-shop")["status"] == "done"
    fake = app.state.fake_paypal
    reversal = copy.deepcopy(fake.rows[-1])
    reversal["transaction_info"].update(
        transaction_id="PAYPALREVERSE0001",
        transaction_event_code="T1101",
        transaction_initiation_date="2026-10-09T12:00:00Z",
        transaction_amount={"currency_code": "USD", "value": "100.00"},
        paypal_reference_id="PAYPALBANK0000001",
    )
    fake.rows.append(reversal)
    fake.balances["balances"][0]["total_balance"]["value"] = "118.21"
    fake.balances["balances"][0]["available_balance"]["value"] = "118.21"
    run = svc.run("paypal-shop")
    assert run["status"] == "done", run
    assert amount(app, "assets:transfers:paypal-shop", "USD") == Decimal("0")
    assert amount(app, "assets:paypal:usd", "USD") == Decimal("118.21")
    assert not [g for g in run["warning_groups"] if g["code"].startswith("transfer_") and g["count"]]


def test_incomplete_conversion_cannot_be_absorbed_into_an_opening_balance(app):
    svc = link_both(app)
    fake = app.state.fake_paypal
    missing = next(row for row in fake.rows if row["transaction_info"]["transaction_id"] == "PAYPALFXUSD000001")
    fake.rows.remove(missing)
    paused = svc.run("paypal-shop")
    assert paused["status"] == "done"
    assert [g for g in paused["warning_groups"] if g["code"] == "paypal_conversion_pending"]
    assert amount(app, "assets:paypal:usd", "USD") == Decimal(0)
    assert amount(app, "assets:paypal:eur", "EUR") == Decimal(0)
    assert not list((app.state.ctx.ledger.journal_dir / "imports" / "paypal-shop").glob("*.journal"))
    fake.rows.append(missing)
    complete = svc.run("paypal-shop")
    assert complete["status"] == "done" and complete["txns_new"] > 0
    assert amount(app, "assets:paypal:usd", "USD") == Decimal("18.21")
    assert amount(app, "assets:paypal:eur", "EUR") == Decimal("52.00")
