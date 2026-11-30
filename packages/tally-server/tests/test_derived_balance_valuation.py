"""A valuation adjustment answers a reported balance. A sum of the file's rows reports nothing (#234)."""

import datetime as dt
import time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from tally_server.app import create_app
from tally_server.settings import Settings
from tally_server.sync.journal_delta import ledger_balance
from tally_server.sync.service import MANUAL_ID

RULES = "skip 1\nfields date, amount, description, code\ndate-format %Y-%m-%d\naccount1 assets:filedrop\n"
HEADER = "date,amount,description,id\n"
ROW = "2026-03-01,100,Payroll,u1\n"
OTHER = "2026-03-02,-20,Grocer,u2\n"
ACCOUNT = "assets:register"
ADJUSTMENT = "Valuation adjustment"


@pytest.fixture
def app(tmp_path):
    app = create_app(
        Settings(
            token="t",
            journal_dir=tmp_path / "journal",
            git_commit=False,
            db_path=":memory:",
            secrets_dir=tmp_path / "secrets",
            inbox_dir=tmp_path / "inbox",
            dist_dir=tmp_path / "dist",
            scheduler="off",
            today=dt.date(2026, 10, 15),
        )
    )
    TestClient(app)
    return app


def valued_upload(app, register):
    svc = app.state.ctx.sync
    svc.add_manual_account(name="Register", ledger_account=ACCOUNT)
    slug = svc.manual_link(ACCOUNT)["external_id"]
    token = svc.stage_upload(slug, "only.csv", register.encode())
    svc.preview_import(slug, token, RULES)
    svc.commit_import(slug, token)
    deadline = time.monotonic() + 10
    while MANUAL_ID in svc._active and time.monotonic() < deadline:
        time.sleep(0.02)
    assert MANUAL_ID not in svc._active
    app.state.ctx.tools.add_account("income:unrealized")
    svc.set_link(MANUAL_ID, slug, valuation_account="income:unrealized")
    (path,) = (svc.inbox_dir(MANUAL_ID) / slug).glob("*-only.csv")
    return path


def book(app):
    return ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD")


def journal(app):
    return "".join(p.read_text() for p in app.state.ctx.ledger.journal_dir.rglob("*.journal"))


def summary(run):
    (account,) = run["accounts"]["accounts"]
    return account


def test_a_row_edited_in_the_file_books_no_adjustment_and_shows_the_difference(app):
    path = valued_upload(app, HEADER + ROW)
    path.write_text(HEADER + ROW.replace("100", "150"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    account = summary(run)
    assert ADJUSTMENT not in journal(app) and book(app) == Decimal("100") and account["valuations"] == 0
    assert account["reconciled"] is False and account["delta"] == "50.00"
    assert account["source_changed"]


def test_a_row_removed_from_the_file_books_no_adjustment(app):
    path = valued_upload(app, HEADER + ROW + OTHER)
    path.write_text(HEADER + OTHER)  # Not the newest row, so the balance date doesn't move back past the change
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert ADJUSTMENT not in journal(app) and book(app) == Decimal("80") and summary(run)["valuations"] == 0
    assert summary(run)["reconciled"] is False


def test_a_new_row_imports_and_stays_reconciled(app):
    path = valued_upload(app, HEADER + ROW)
    path.write_text(HEADER + ROW + OTHER)
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 1 and ADJUSTMENT not in journal(app) and book(app) == Decimal("80")
    assert summary(run)["reconciled"] is True


def test_a_reported_balance_still_books_its_adjustment(app):
    path = valued_upload(app, HEADER + ROW)
    (path.parent / "balances.csv").write_text("date,balance\n2026-03-01,150\n")
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert ADJUSTMENT in journal(app) and book(app) == Decimal("150") and summary(run)["valuations"] == 1


def test_a_reported_balance_matching_the_book_books_nothing_after_a_row_edit(app):
    path = valued_upload(app, HEADER + ROW)
    (path.parent / "balances.csv").write_text("date,balance\n2026-03-01,100\n")
    path.write_text(HEADER + ROW.replace("100", "150"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert ADJUSTMENT not in journal(app) and book(app) == Decimal("100") and summary(run)["valuations"] == 0


def test_a_derived_balance_keeps_its_dated_freshness_inputs(app):
    path = valued_upload(app, HEADER + ROW)
    path.write_text(HEADER + ROW + OTHER)
    app.state.ctx.sync.run(MANUAL_ID)
    row = app.state.ctx.db.one("SELECT last_balance_date_reported, dated_balance FROM account_state")
    assert row["last_balance_date_reported"] == 1 and row["dated_balance"] == "80"
