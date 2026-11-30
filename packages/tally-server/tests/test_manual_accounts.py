"""Manual accounts: created in the UI on the built-in `manual` feed, fed by the import wizard or a recorded
statement balance, reconciled by the same engine as a bank feed."""

import datetime as dt
import time
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tally_core.models import LedgerError
from tally_server.app import create_app
from tally_server.errors import ApiError
from tally_server.settings import Settings
from tally_server.sync.journal_delta import ledger_balance
from tally_server.sync.service import MANUAL_ID, STAGING_DIR

FIXTURES = Path(__file__).resolve().parents[2] / "tally-connectors" / "tests" / "fixtures" / "filedrop"
TOKEN = "t"
TODAY = dt.date(2026, 10, 15)
LEDGER = "assets:retirement:workplace-401k"
GAINS = "income:unrealized-gains:workplace-401k"


@pytest.fixture
def app(tmp_path):
    s = Settings(
        token=TOKEN,
        journal_dir=tmp_path / "journal",
        git_commit=False,
        db_path=":memory:",
        secrets_dir=tmp_path / "secrets",
        inbox_dir=tmp_path / "inbox",
        dist_dir=tmp_path / "dist",
        scheduler="off",
        today=TODAY,
    )
    return create_app(s)


@pytest.fixture
def svc(app):
    return app.state.ctx.sync


@pytest.fixture
def client(app):
    c = TestClient(app)
    c.cookies.set("tally_token", TOKEN)
    return c


def _journal(app) -> str:
    jd = app.state.ctx.ledger.journal_dir
    return "\n".join(p.read_text() for p in sorted((jd / "imports" / MANUAL_ID).glob("20*.journal")))


def _wait(svc, run_id: int) -> dict:
    for _ in range(50):
        run = svc.get_run(run_id)
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(0.1)
    raise AssertionError("run never finished")


def _poll(client, run_id: int, back: str = "") -> tuple[str, dict]:
    for _ in range(50):
        r = client.get(f"/b/default/sync/runs/{run_id}/status", params={"back": back} if back else None)
        assert r.status_code == 200
        if "hx-trigger" not in r.text:
            return r.text, dict(r.headers)
        time.sleep(0.1)
    raise AssertionError("run never finished")


# ------------------------------------------------------------------ service
def test_builtin_feed_exists_and_is_never_clobbered(app, svc):
    conn = next(c for c in svc.list_connectors() if c["id"] == MANUAL_ID)
    assert conn["kind"] == "filedrop" and conn["builtin"] and conn["has_secret"] and conn["name"] == "Manual imports"
    assert svc.list_connectors()[-1]["id"] == MANUAL_ID  # always listed last
    svc.db.execute("UPDATE connectors SET display_name='Ours' WHERE id=?", (MANUAL_ID,))
    svc.ensure_builtin()
    assert svc.db.one("SELECT display_name FROM connectors WHERE id=?", (MANUAL_ID,))["display_name"] == "Ours"
    assert svc.run(MANUAL_ID)["status"] == "done"  # an empty feed refreshes to nothing, without complaint


def test_manual_id_is_reserved(app, svc, tmp_path):
    with pytest.raises(ApiError, match="reserved"):
        svc.register("strike", display_name="Strike", connector_id=MANUAL_ID, secret="k")
    assert not (tmp_path / "secrets" / MANUAL_ID).exists()
    svc.register("filedrop", display_name="Ours", connector_id=MANUAL_ID, secret=None)  # same kind: fine
    svc.db.execute("UPDATE connectors SET kind='strike' WHERE id=?", (MANUAL_ID,))
    with pytest.raises(RuntimeError, match="reserved for the built-in"):
        svc.ensure_builtin()
    svc.db.execute("UPDATE connectors SET kind='filedrop', config_json='{}' WHERE id=?", (MANUAL_ID,))
    with pytest.raises(RuntimeError, match="reserved for the built-in"):
        svc.ensure_builtin()


def test_starting_balance_outcome_is_reported_honestly(app, svc, tmp_path):
    """When the opening balance cannot be booked right away, nothing pretends it was: no 'at the bank' figure,
    and the caller learns the run was queued."""
    app.state.ctx.settings.sync_daily_budget = 0
    link = svc.add_manual_account(name="HSA", ledger_account="assets:hsa", opening=Decimal(100), opening_date=TODAY)
    assert link["opening_run"] == "queued" and link["last_balance"] is None
    assert ledger_balance(app.state.ctx.ledger, "assets:hsa", "USD") == 0
    app.state.ctx.settings.sync_daily_budget = 20
    assert svc.run(MANUAL_ID)["status"] == "done"
    assert ledger_balance(app.state.ctx.ledger, "assets:hsa", "USD") == 100
    assert svc.manual_link("assets:hsa")["last_balance"] == "100.00"
    link = svc.add_manual_account(name="Cash", ledger_account="assets:cash", opening=Decimal(5), opening_date=TODAY)
    assert link["opening_run"] == "done" and link["last_balance"] is None  # the run wrote it; ask again
    assert svc.manual_link("assets:cash")["last_balance"] == "5.00"


def test_money_is_validated_before_any_side_effect(app, svc, tmp_path):
    for bad in (Decimal("Infinity"), Decimal("NaN"), Decimal("1e20")):
        with pytest.raises(ApiError, match="plain number"):
            svc.add_manual_account(name="Bad", ledger_account="assets:bad", opening=bad, opening_date=TODAY)
    assert not (tmp_path / "inbox" / MANUAL_ID / "bad").exists()
    assert "assets:bad" not in app.state.ctx.ledger.account_names(declared_only=True)
    svc.add_manual_account(name="Bad", ledger_account="assets:bad")  # the name is still free
    with pytest.raises(ApiError, match="plain number"):
        svc.record_balance(svc.manual_link("assets:bad")["external_id"], TODAY, Decimal("1e300"))


def test_recording_a_balance_turns_checking_on(app, svc):
    svc.add_manual_account(name="Wallet", ledger_account="assets:wallet", assert_balance=False)
    assert svc.manual_link("assets:wallet")["assert_balance"] is False
    run = _wait(svc, svc.record_balance(svc.manual_link("assets:wallet")["external_id"], TODAY, Decimal(100))["id"])
    assert run["status"] == "done"
    assert svc.manual_link("assets:wallet")["assert_balance"] is True
    assert ledger_balance(app.state.ctx.ledger, "assets:wallet", "USD") == 100  # not a silent no-op


def test_add_manual_account_with_a_starting_balance(app, svc, tmp_path):
    ledger = app.state.ctx.ledger
    link = svc.add_manual_account(
        name="Workplace 401(k)",
        ledger_account=LEDGER,
        opening=Decimal("10000"),
        opening_date=dt.date(2026, 3, 31),
        valuation_account=GAINS,
    )
    assert link["external_id"].startswith("workplace-401k-") and link["status"] == "mapped"
    assert link["assert_balance"] is True and link["valuation_account"] == GAINS
    assert link["external"]["name"] == "Workplace 401(k)" and link["opening_run"] == "done"
    assert svc.manual_link(LEDGER)["last_balance"] == "10000.00"  # written by the run, never assumed
    assert set(ledger.account_names(declared_only=True)) >= {LEDGER, GAINS}
    folder = tmp_path / "inbox" / MANUAL_ID / link["external_id"]
    assert (folder / "balances.csv").read_text() == "date,balance,currency\n2026-03-31,10000.00,USD\n"
    assert '"name": "Workplace 401(k)"' in (folder / "account.json").read_text()
    assert svc.manual_link(LEDGER)["external_id"] == link["external_id"] and svc.manual_link("assets:x") is None

    # A starting balance is booked right away (creation ran a refresh), so the page shows what was typed.
    run = svc.list_runs(1)[0]
    assert run["status"] == "done" and run["error"] is None, run
    (s,) = run["accounts"]["accounts"]
    assert s["opening"] == "10000.00" and s["reconciled"] is True
    assert svc.links(MANUAL_ID)[0]["needs_reconciliation"] is False
    assert "Opening balance: Manual imports Workplace 401(k)" in _journal(app)
    assert svc.run(MANUAL_ID)["txns_new"] == 0  # and a second refresh changes nothing
    assert ledger_balance(ledger, LEDGER, "USD") == 10000
    assert "= $10,000.00" in (ledger.journal_dir / "imports" / MANUAL_ID / "assertions.journal").read_text()

    # A later statement: the difference is booked to the gains account.
    run = _wait(svc, svc.record_balance(link["external_id"], dt.date(2026, 6, 30), Decimal("10500"))["id"])
    assert run["status"] == "done" and run["error"] is None, run
    assert ledger_balance(ledger, LEDGER, "USD") == 10500 and ledger_balance(ledger, GAINS, "USD") == -500

    # Correcting a statement already booked replaces the point in the file but is never posted twice: the
    # engine warns, as it does for any feed, and the books keep the first figure.
    run = _wait(svc, svc.record_balance(link["external_id"], dt.date(2026, 6, 30), Decimal("10600"))["id"])
    assert (folder / "balances.csv").read_text().count("2026-06-30") == 1
    assert run["status"] == "done" and run["error"] is None
    assert any("changed since its valuation was booked" in w for w in run["warnings"])
    assert ledger_balance(ledger, LEDGER, "USD") == 10500

    # While a refresh is running, recording another balance saves the file and leaves the refresh to the next run.
    svc._active[MANUAL_ID] = 999
    try:
        assert svc.record_balance(link["external_id"], dt.date(2026, 9, 30), Decimal("11000")) is None
    finally:
        del svc._active[MANUAL_ID]
    run = svc.run(MANUAL_ID)
    assert run["status"] == "done" and ledger_balance(ledger, LEDGER, "USD") == 11000


def test_completed_manual_statement_mismatch_reaches_check_book(app, svc):
    link = svc.add_manual_account(
        name="Cash", ledger_account="assets:cash", opening=Decimal("10"), opening_date=TODAY
    )
    run = _wait(svc, svc.record_balance(link["external_id"], TODAY, Decimal("25"))["id"])
    assert run["status"] == "done", run
    assert svc.manual_link("assets:cash")["needs_reconciliation"] is True
    check = app.state.ctx.tools.check_book()
    assert check.startswith("ERROR: Journal checks passed. Feed balances need reconciliation")
    assert "feed reported $25.00" in check and "book has $10.00" in check
    pending = svc.db.execute(
        "INSERT INTO sync_runs(connector_id, started_at, status) VALUES('manual', '2026-10-15', 'running')"
    ).lastrowid
    assert "not yet synced" in app.state.ctx.tools.check_book()
    assert not app.state.ctx.tools.check_book().startswith("ERROR:")
    svc.db.execute("UPDATE sync_runs SET status='failed' WHERE id=?", (pending,))
    assert app.state.ctx.tools.check_book().startswith("ERROR:")


def test_add_manual_account_validation(app, svc):
    with pytest.raises(ApiError, match="letter or digit"):
        svc.add_manual_account(name="???", ledger_account="assets:x")
    with pytest.raises(ApiError, match="assets:name or liabilities:name"):
        svc.add_manual_account(name="Fees", ledger_account="expenses:fees")
    with pytest.raises(ApiError, match="currency"):
        svc.add_manual_account(name="Coins", ledger_account="assets:coins", currency="gold coins")
    with pytest.raises(ApiError, match="starting balance needs balance checking"):
        svc.add_manual_account(
            name="Venmo", ledger_account="assets:venmo", opening=Decimal(1), opening_date=TODAY, assert_balance=False
        )
    with pytest.raises(ApiError, match="needs the date"):
        svc.add_manual_account(name="Venmo", ledger_account="assets:venmo", opening=Decimal(1))
    with pytest.raises(ApiError, match="must differ"):
        svc.add_manual_account(name="Venmo", ledger_account="assets:venmo", valuation_account="assets:venmo")
    svc.add_manual_account(name="Venmo", ledger_account="assets:venmo", assert_balance=False)
    with pytest.raises(ApiError, match="already exists"):
        svc.add_manual_account(name="venmo!", ledger_account="assets:venmo2")  # same slug
    with pytest.raises(ApiError, match="already linked to the manual feed"):
        svc.add_manual_account(name="Venmo two", ledger_account="assets:venmo")
    assert app.state.ctx.ledger.journal_dir.joinpath("accounts.journal").read_text().count("assets:venmo") == 1
    with pytest.raises(ApiError, match="no manual account"):
        svc.record_balance("nope", TODAY, Decimal(1))


def test_debts_are_stored_with_the_ledger_sign(app, svc, tmp_path):
    svc.add_manual_account(
        name="Car loan", ledger_account="liabilities:loans:car", opening=Decimal("5000"), opening_date=TODAY
    )
    assert (
        (tmp_path / "inbox" / MANUAL_ID / svc.manual_link("liabilities:loans:car")["external_id"] / "balances.csv")
        .read_text()
        .endswith("-5000.00,USD\n")
    )
    run = svc.run(MANUAL_ID)
    assert run["status"] == "done" and ledger_balance(app.state.ctx.ledger, "liabilities:loans:car", "USD") == -5000


def test_import_wizard_service(app, svc, tmp_path):
    ledger = app.state.ctx.ledger
    svc.add_manual_account(name="Plan 401k", ledger_account=LEDGER, valuation_account=GAINS)
    slug = svc.manual_link(LEDGER)["external_id"]
    data = (FIXTURES / "k401" / "contributions.csv").read_bytes()
    stored = svc.stage_upload(slug, "Contributions.CSV", data)
    assert stored == "2026-10-15-contributions.csv"
    staging = tmp_path / "inbox" / MANUAL_ID / STAGING_DIR / slug
    assert (staging / stored).read_bytes() == data
    assert svc.list_files(MANUAL_ID) == {slug: [{"name": "account.json", **svc.list_files(MANUAL_ID)[slug][0]}]}
    assert svc.run(MANUAL_ID)["txns_new"] == 0  # staged files are invisible to a refresh
    assert not (ledger.journal_dir / "imports").exists()
    with pytest.raises(ApiError, match="preview the file"):
        svc.commit_import(slug, stored)
    with pytest.raises(ApiError, match="hledger could not read"):
        svc.preview_import(
            slug,
            stored,
            "skip 1\nfields date, amount, description\ndate-format %d/%m/%Y\naccount1 assets:filedrop\n",
        )
    rules = "skip 1\nfields date, amount, description, id, memo\ndate-format %Y-%m-%d\naccount1 assets:filedrop\ncode %id\ncomment %memo\n"
    txns = svc.preview_import(slug, stored, rules)
    assert len(txns) == 5 and txns[0].posted == dt.date(2026, 4, 15) and txns[-1].amount == Decimal("-12.50")
    assert (staging / (stored + ".rules")).read_text() == rules
    for name, kind in (("../x.csv", "not_found"), ("nope.csv", "not_found"), ("x.txt", "not_found")):
        with pytest.raises(ApiError) as e:
            svc.staged_file(slug, name)
        assert e.value.code == kind
    with pytest.raises(ApiError, match="upload a .csv"):
        svc.stage_upload(slug, "x.xlsx", b"x")
    assert svc.stage_upload(slug, "Venmo Export (1).CSV", b"a,b\n1,2\n") == "2026-10-15-venmo-export-1.csv"
    # a second same-day upload of the same name never replaces the first, staged or already imported
    assert svc.stage_upload(slug, "Venmo Export (1).CSV", b"a,b\n3,4\n") == "2026-10-15-venmo-export-1-2.csv"
    assert svc.stage_upload(slug, "contributions.csv", b"a,b\n") == "2026-10-15-contributions-2.csv"
    (staging / "2026-10-15-contributions-2.csv").unlink()

    run = svc.commit_import(slug, stored)
    assert run is not None
    run = _wait(svc, run["id"])
    assert run["status"] == "done" and run["txns_new"] == 5, run
    folder = tmp_path / "inbox" / MANUAL_ID / slug
    assert sorted(p.name for p in folder.iterdir()) == [
        "2026-10-15-contributions.csv",
        "2026-10-15-contributions.csv.rules",
        "account.json",
    ]
    assert sorted(p.name for p in staging.iterdir()) == [  # the unpreviewed ones stay
        "2026-10-15-venmo-export-1-2.csv",
        "2026-10-15-venmo-export-1.csv",
    ]
    assert svc.stage_upload(slug, "contributions.csv", b"a,b\n") == "2026-10-15-contributions-2.csv"  # live one kept
    assert f"ext_id:manual:{slug}:c-2026-04-15-er" in _journal(app)
    assert ledger_balance(ledger, LEDGER, "USD") == Decimal("1487.50")
    # No statement was recorded, so the balance is what the file says and there is nothing to reconcile against.
    assert svc.links(MANUAL_ID)[0]["needs_reconciliation"] is False


# ---------------------------------------------------------------------- UI
def test_balances_and_new_account_page(client):
    r = client.get("/b/default/balances")
    assert r.status_code == 200 and 'href="/b/default/accounts/new"' in r.text and "Add account" in r.text
    r = client.get("/b/default/accounts/new")
    assert (
        r.status_code == 200
        and 'action="/b/default/accounts"' in r.text
        and 'name="opening_date" value="2026-10-15"' in r.text
    )
    assert "No transactions" not in r.text  # not swallowed by /accounts/{name}


def test_create_import_and_record_balance_in_the_browser(client, app, svc, tmp_path):
    ledger = app.state.ctx.ledger
    # validation errors re-render the form with the values kept, at 200
    r = client.post("/b/default/accounts", data={"name": "", "kind": "asset"})
    assert r.status_code == 200 and "letter or digit" in r.text and 'action="/b/default/accounts"' in r.text
    r = client.post(
        "/b/default/accounts",
        data={"name": "HSA", "opening": "abc", "opening_date": "2026-01-31", "assert_balance": "on"},
    )
    assert r.status_code == 200 and "Starting balance must be a number" in r.text and 'value="HSA"' in r.text

    r = client.post(
        "/b/default/accounts",
        data={"name": "HSA", "kind": "asset", "currency": "USD", "assert_balance": "on", "market_valued": "on"},
        follow_redirects=False,
    )
    assert r.status_code == 303 and r.headers["location"] == "/b/default/accounts/assets:hsa"
    link = svc.manual_link("assets:hsa")
    assert link["valuation_account"] == "income:unrealized-gains:hsa" and link["external_id"].startswith("hsa-")

    r = client.get("/b/default/accounts/assets:hsa")
    assert (
        r.status_code == 200
        and 'href="/b/default/accounts/assets:hsa/import"' in r.text
        and "Record a balance" in r.text
    )
    assert 'hx-post="/b/default/accounts/assets:hsa/balance"' in r.text
    assert "Record a balance" not in client.get("/b/default/accounts/equity:unclassified").text  # not a manual account
    r = client.get("/b/default/accounts/equity:unclassified/import")
    assert r.status_code == 200 and "not an account you keep by hand" in r.text

    # the wizard: upload -> mapping form with the sample -> preview (bad date format, then good) -> import
    r = client.get("/b/default/accounts/assets:hsa/import")
    assert (
        r.status_code == 200 and 'action="/b/default/accounts/assets:hsa/import"' in r.text and 'type="file"' in r.text
    )
    r = client.post("/b/default/accounts/assets:hsa/import", files={"file": ("x.txt", b"x", "text/plain")})
    assert r.status_code == 200 and "upload a .csv" in r.text
    venmo = (FIXTURES / "venmo" / "venmo.csv").read_bytes()
    r = client.post("/b/default/accounts/assets:hsa/import", files={"file": ("Venmo.csv", venmo, "text/csv")})
    assert r.status_code == 200 and "What the file looks like" in r.text
    assert '<th scope="col">Amount (total)</th>' in r.text and "Dinner split" in r.text
    assert 'action="/b/default/accounts/assets:hsa/import/2026-10-15-venmo.csv/preview"' in r.text
    assert '<option value="2" selected>Amount (total)</option>' in r.text  # the guess is preselected
    mapping = {"date": "0", "description": "1", "amount": "2", "amount_mode": "signed_in", "skip": "1"}
    r = client.post(
        "/b/default/accounts/assets:hsa/import/2026-10-15-venmo.csv/preview",
        data={**mapping, "date_format": "%Y-%m-%d"},
    )
    assert r.status_code == 200 and "hledger could not read it" in r.text and "What will be imported" not in r.text
    r = client.post(
        "/b/default/accounts/assets:hsa/import/2026-10-15-venmo.csv/preview",
        data={**mapping, "date_format": "%m/%d/%Y"},
    )
    assert r.status_code == 200 and "What will be imported" in r.text and "Import 2 transactions" in r.text
    assert "−$1,200.00" in r.text and "$25.00" in r.text
    assert 'action="/b/default/accounts/assets:hsa/import/2026-10-15-venmo.csv/run"' in r.text
    r = client.post("/b/default/accounts/assets:hsa/import/2026-10-15-venmo.csv/run", headers={"HX-Request": "true"})
    assert r.status_code == 200 and r.headers["HX-Redirect"] == "/b/default/accounts/assets:hsa#account-imports"
    run_id = svc.list_runs(1)[0]["id"]
    html, headers = _poll(client, run_id, back="/b/default/accounts/assets:hsa")
    assert (
        "done" in html and headers.get("hx-redirect") == "/b/default/accounts/assets:hsa" and "hx-swap-oob" not in html
    )
    assert ledger_balance(ledger, "assets:hsa", "USD") == -1175
    r = client.get("/b/default/accounts/assets:hsa")
    assert "Rent" in r.text and "Dinner split" in r.text
    before_runs = len(svc.list_runs(100))
    repeat = client.post("/b/default/accounts/assets:hsa/import/2026-10-15-venmo.csv/run")
    assert "Statement history" in repeat.text and len(svc.list_runs(100)) == before_runs
    assert len(svc.import_history(link["external_id"])) == 1

    # a statement balance: the shortfall is booked to unrealized gains and the account reconciles
    r = client.post("/b/default/accounts/assets:hsa/balance", data={"date": "2026-09-30", "balance": "-1,000"})
    assert r.status_code == 200 and 'class="run-status' in r.text
    html, headers = _poll(client, svc.list_runs(1)[0]["id"], back="/b/default/accounts/assets:hsa")
    assert "done" in html and headers.get("hx-redirect") == "/b/default/accounts/assets:hsa"
    assert ledger_balance(ledger, "assets:hsa", "USD") == -1000
    assert ledger_balance(ledger, "income:unrealized-gains:hsa", "USD") == -175
    r = client.get("/b/default/accounts/assets:hsa")
    assert "Last statement −$1,000.00" in r.text and "books off by" not in r.text
    r = client.post("/b/default/accounts/assets:hsa/balance", data={"date": "nope", "balance": "1"})
    assert r.status_code == 200 and 'class="error"' in r.text and "Date must be a date" in r.text

    # Statement uploads belong to accounts; the built-in implementation feed is absent from Feeds.
    r = client.get("/b/default/connectors")
    assert r.status_code == 200 and "No feeds yet" in r.text and "--kind filedrop" not in r.text
    assert 'id="connector-manual"' not in r.text
    assert "Statement history" in client.get("/b/default/accounts/assets:hsa").text


def test_rename_keeps_balance_folder_and_import_identity(client, app, svc, tmp_path):
    import json

    old, new = "assets:hsa", "assets:health:family-hsa"
    link = svc.add_manual_account(name="HSA", ledger_account=old, opening=Decimal(100), opening_date=TODAY)
    folder = svc.inbox_dir(MANUAL_ID) / link["external_id"]
    source = (folder / "balances.csv").read_bytes()
    metadata = (folder / "account.json").read_bytes()
    staged = svc.db.query("SELECT * FROM staged_accounts")
    imported = svc.db.query("SELECT * FROM imported_txns")
    response = client.post(f"/b/default/accounts/{old}/rename", data={"ledger_account": new}, follow_redirects=False)
    assert response.status_code == 303, response.text
    assert response.headers["location"] == f"/b/default/accounts/{new}"
    assert svc.manual_link(old) is None
    renamed = svc.manual_link(new)
    assert renamed["external_id"] == link["external_id"]
    assert renamed["written_account"] == new
    assert renamed["last_balance"] == "100.00"
    assert (folder / "account.json").read_bytes() == metadata
    assert json.loads(metadata)["name"] == "HSA"
    assert svc.db.query("SELECT * FROM staged_accounts") == staged
    assert (folder / "balances.csv").read_bytes() == source
    assert svc.db.query("SELECT * FROM imported_txns") == imported
    assert ledger_balance(app.state.ctx.ledger, new, "USD") == Decimal(100)
    assert old not in app.state.ctx.ledger.account_names()
    app.state.ctx.ledger.check()
    run = svc.run(MANUAL_ID)
    assert run["status"] == "done" and run["txns_new"] == 0
    assert ledger_balance(app.state.ctx.ledger, new, "USD") == Decimal(100)
    assert json.loads((folder / "account.json").read_text())["name"] == "HSA"
    assert json.loads(svc.db.one("SELECT snapshot_json FROM staged_accounts")["snapshot_json"])["name"] == "HSA"
    assert "Rename account" in client.get(f"/b/default/accounts/{new}").text


def test_rename_parent_updates_descendants_valuation_and_retired_destinations(app, svc):
    from tally_server.accounts import add_accounts

    old, new = "assets:old", "assets:new"
    svc.add_manual_account(name="Child", ledger_account=old + ":child", opening=Decimal(7), opening_date=TODAY)
    add_accounts(app.state.ctx, [old, "assets:oldish", "assets:other"])
    svc.db.execute("INSERT INTO account_destinations VALUES('removed', 'external', 'default', ?)", (old + ":child",))
    svc.db.execute("UPDATE account_links SET valuation_account=? WHERE connector_id='manual'", (old,))
    svc.rename_account(old, new)
    assert svc.manual_link(new + ":child")["valuation_account"] == new
    assert svc.db.one("SELECT ledger_account FROM account_destinations")["ledger_account"] == new + ":child"
    assert "assets:oldish" in app.state.ctx.ledger.account_names(declared_only=True)
    assert ledger_balance(app.state.ctx.ledger, new + ":child", "USD") == Decimal(7)


@pytest.mark.parametrize(
    "new",
    ["assets:occupied", "liabilities:hsa", "assets:hsa:child", "assets", "assets:bad\ninclude evil", "assets:hsa"],
)
def test_rename_invalid_or_collision_has_no_writes(app, svc, new):
    from tally_server.accounts import add_accounts

    svc.add_manual_account(name="HSA", ledger_account="assets:hsa", opening=Decimal(100), opening_date=TODAY)
    add_accounts(app.state.ctx, ["assets:occupied"])
    before = {p: p.read_bytes() for p in app.state.ctx.ledger.journal_dir.rglob("*.journal")}
    links = svc.links(MANUAL_ID)
    with pytest.raises((ApiError, LedgerError), match="account|Account|path|Path|type"):
        svc.rename_account("assets:hsa", new)
    assert {p: p.read_bytes() for p in before} == before
    assert svc.links(MANUAL_ID) == links


def test_rename_db_failure_restores_journals_and_metadata(app, svc, monkeypatch):
    svc.add_manual_account(name="HSA", ledger_account="assets:hsa", opening=Decimal(100), opening_date=TODAY)
    before = {p: p.read_bytes() for p in app.state.ctx.ledger.journal_dir.rglob("*.journal")}
    folder = svc.inbox_dir(MANUAL_ID) / svc.manual_link("assets:hsa")["external_id"]
    metadata = (folder / "account.json").read_bytes()
    links = svc.links(MANUAL_ID)
    svc.db.execute("INSERT INTO account_destinations VALUES('removed', 'external', 'default', 'assets:hsa')")
    destinations = svc.db.query("SELECT * FROM account_destinations")
    execute = svc.db.execute

    def fail(sql, params=()):
        if sql.startswith("UPDATE account_destinations"):
            raise RuntimeError("synthetic database failure")
        return execute(sql, params)

    monkeypatch.setattr(svc.db, "execute", fail)
    with pytest.raises(RuntimeError, match="synthetic"):
        svc.rename_account("assets:hsa", "assets:renamed")
    assert {p: p.read_bytes() for p in before} == before
    assert (folder / "account.json").read_bytes() == metadata
    assert svc.links(MANUAL_ID) == links
    assert svc.db.query("SELECT * FROM account_destinations") == destinations


def test_rename_refuses_active_refresh_and_connection_lock(app, svc):
    svc.add_manual_account(name="HSA", ledger_account="assets:hsa")
    svc._active[MANUAL_ID] = 1
    with pytest.raises(ApiError, match="running feed"):
        svc.rename_account("assets:hsa", "assets:new")
    svc._active.clear()
    with svc.connection_lock(MANUAL_ID), pytest.raises(ApiError, match="running"):
        svc.rename_account("assets:hsa", "assets:new")


def test_rename_form_preserves_invalid_path(client, svc):
    svc.add_manual_account(name="HSA", ledger_account="assets:hsa")
    response = client.get("/b/default/accounts/assets:hsa/rename")
    assert 'action="/b/default/accounts/assets:hsa/rename"' in response.text
    response = client.post("/b/default/accounts/assets:hsa/rename", data={"ledger_account": "liabilities:wrong"})
    assert "Keep the same account type" in response.text
    assert 'value="liabilities:wrong"' in response.text


@pytest.mark.parametrize("path", ["", "assets:collateral:lava-bitcoin"])
def test_full_path_in_name_is_rejected_without_writes(client, app, svc, tmp_path, path):
    before = {p: p.read_bytes() for p in app.state.ctx.ledger.journal_dir.rglob("*.journal")}
    links = svc.links(MANUAL_ID)
    response = client.post(
        "/b/default/accounts",
        data={"name": "assets:collateral:lava-bitcoin", "ledger_account": path, "currency": "BTC", "opening": "0.2"},
    )
    assert response.status_code == 200
    assert "Put the full account path in Ledger path" in response.text
    assert 'value="assets:collateral:lava-bitcoin"' in response.text
    assert 'value="0.2"' in response.text
    assert '<details class="field field-wide" open>' in response.text
    assert svc.links(MANUAL_ID) == links
    assert not list((tmp_path / "inbox").rglob("account.json"))
    assert {p: p.read_bytes() for p in before} == before


@pytest.mark.parametrize(
    ("name", "path", "currency"),
    [
        ("Lava Bitcoin", "assets:collateral:lava-bitcoin", "BTC"),
        ("Workplace 401(k)", "assets:retirement:401(k)", "USD"),
    ],
)
def test_explicit_full_account_path_is_preserved(client, app, svc, name, path, currency):
    response = client.post(
        "/b/default/accounts",
        data={"name": name, "ledger_account": path, "currency": currency},
        follow_redirects=False,
    )
    assert response.status_code == 303
    assert response.headers["location"] == f"/b/default/accounts/{path}"
    assert svc.manual_link(path)["ledger_account"] == path
    assert path in app.state.ctx.ledger.account_names(declared_only=True)
    app.state.ctx.ledger.check()


def test_create_account_recovers_missing_builtin_without_relocking(svc):
    svc.db.execute("DELETE FROM connectors WHERE id='manual'")
    link = svc.add_manual_account(name="Recovered", ledger_account="assets:recovered")
    assert link["ledger_account"] == "assets:recovered"
    assert svc.manual_link("assets:recovered")
