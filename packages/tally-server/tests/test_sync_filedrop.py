"""End-to-end: files in an inbox folder -> sync engine -> journal with valuation adjustments."""

import datetime as dt
import shutil
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tally_server import cli
from tally_server.accounts import add_accounts
from tally_server.app import create_app
from tally_server.db.connection import Database
from tally_server.errors import ApiError
from tally_server.settings import Settings
from tally_server.sync.journal_delta import ledger_balance

FIXTURES = Path(__file__).resolve().parents[2] / "tally-connectors" / "tests" / "fixtures" / "filedrop"
TOKEN = "t"
TODAY = dt.date(2026, 10, 15)
LEDGER = "assets:retirement:401k"
GAINS = "income:unrealized-gains:401k"


@pytest.fixture
def inbox(tmp_path):
    root = tmp_path / "inbox" / "hi"
    shutil.copytree(FIXTURES / "k401", root / "401k")
    return root


@pytest.fixture
def app(tmp_path, inbox):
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
    app = create_app(s)
    app.state.ctx.sync.register("filedrop", display_name="Acme Retirement", connector_id="hi", secret=None)
    return app


@pytest.fixture
def svc(app):
    return app.state.ctx.sync


@pytest.fixture
def api(app):
    return TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})


def _link(app, svc, **kw):
    add_accounts(app.state.ctx, [LEDGER, GAINS])
    return svc.set_link("hi", "401k", ledger_account=LEDGER, valuation_account=GAINS, **kw)


def _journal(app) -> str:
    jd = app.state.ctx.ledger.journal_dir
    return "\n".join(p.read_text() for p in sorted((jd / "imports" / "hi").glob("20*.journal")))  # not assertions


def test_register_defaults_and_discovery(app, svc, inbox):
    conn = next(c for c in svc.list_connectors() if c["id"] == "hi")
    assert conn["has_secret"] is True  # no secret needed, so Refresh is allowed
    assert Path(svc.config("hi")["dir"]) == inbox.resolve() and svc.config("hi")["institution"] == "Acme Retirement"
    run = svc.run("hi")
    assert run["status"] == "done" and run["txns_new"] == 0 and run["error"] is None
    (link,) = svc.links("hi")
    assert link["status"] == "unmapped" and link["external"]["name"] == "401(k)"
    assert link["last_balance"] == "13050.00" and link["external"]["balance_points"] == 2
    assert not (app.state.ctx.ledger.journal_dir / "imports").exists()


def test_valuation_adjustments_reconcile_the_account(app, svc, inbox):
    ledger = app.state.ctx.ledger
    svc.run("hi")
    link = _link(app, svc)
    assert link["valuation_account"] == GAINS
    run = svc.run("hi")
    assert run["status"] == "done" and run["error"] is None, run
    assert run["txns_new"] == 5 and run["txns_skipped"] == 0
    (s,) = run["accounts"]["accounts"]
    assert s["opening"] == "10000.00" and s["valuations"] == 1 and s["reconciled"] is True
    text = _journal(app)
    assert "2026-03-31 * Opening balance: Acme Retirement 401(k)" in text
    assert "ext_id:hi:401k:c-2026-04-15-er" in text and "; memo: Q2 match" in text
    assert "2026-06-30 * Valuation adjustment: Acme Retirement 401(k)  ; ext_id:hi:valuation:401k:2026-06-30" in text
    assert f"{LEDGER:<40} $1,562.50\n    {GAINS}" in text  # 13050 - 10000 - 1487.50
    assert "valuation:401k:2026-03-31" not in text  # the first statement is the opening balance, no adjustment
    assertions = (ledger.journal_dir / "imports/hi/assertions.journal").read_text()
    assert "2026-06-30 * Balance check: Acme Retirement 401(k)" in assertions and "= $13,050.00" in assertions
    assert ledger_balance(ledger, LEDGER, "USD") == 13050
    assert ledger_balance(ledger, GAINS, "USD") == -1562.50

    # Re-running imports nothing and books nothing.
    run = svc.run("hi")
    assert run["txns_new"] == 0 and run["txns_skipped"] == 5 and run["accounts"]["accounts"][0]["valuations"] == 0
    assert text == _journal(app)

    # A new quarterly statement: exactly one new adjustment, dated that statement.
    with (inbox / "401k" / "balances.csv").open("a") as f:
        f.write("2026-09-30,14000.00\n")
    run = svc.run("hi")
    assert run["error"] is None and run["warnings"] == [] and run["accounts"]["accounts"][0]["valuations"] == 1
    assert "2026-09-30 * Valuation adjustment" in _journal(app) and f"{LEDGER:<40} $950.00" in _journal(app)
    assert ledger_balance(ledger, LEDGER, "USD") == 14000 and svc.links("hi")[0]["needs_reconciliation"] is False

    # An old statement balance edited after it was booked: warn, never double-post.
    bal = inbox / "401k" / "balances.csv"
    bal.write_text(bal.read_text().replace("13050.00", "13000.00"))
    run = svc.run("hi")
    assert run["status"] == "done" and run["error"] is None
    assert any("balance for 2026-06-30 changed since its valuation was booked" in w for w in run["warnings"])
    assert _journal(app).count("Valuation adjustment") == 2

    # The index is exactly what the journal holds: txns + opening + the two written valuations. The matching
    # first statement never got an entry, so a rebuild changes nothing about what the next run does.
    before = sorted(r["ext_txn_id"] for r in svc.db.query("SELECT ext_txn_id FROM imported_txns"))
    assert svc.rebuild_index() == 5 + 1 + 2
    assert sorted(r["ext_txn_id"] for r in svc.db.query("SELECT ext_txn_id FROM imported_txns")) == before
    assert "hi:valuation:401k:2026-03-31" not in before
    run = svc.run("hi")
    assert run["txns_new"] == 0 and run["accounts"]["accounts"][0]["valuations"] == 0
    assert any("balance for 2026-06-30 changed" in w for w in run["warnings"])
    assert _journal(app).count("Valuation adjustment") == 2


def test_history_start_skips_old_statements(app, svc):
    svc.run("hi")
    _link(app, svc, history_start="2026-05-01")
    run = svc.run("hi")
    (s,) = run["accounts"]["accounts"]
    assert s["new"] == 3 and s["opening"] == "12312.50"  # 13050 - (500 + 250 - 12.50): seeded from the June statement
    assert s["valuations"] == 0 and s["reconciled"] is True


def test_duplicate_exports_are_noops_on_first_and_later_syncs(app, svc, inbox):
    folder = inbox / "401k"
    source = folder / "contributions.csv"
    shutil.copyfile(source, folder / "a-copy.csv")
    svc.run("hi")
    _link(app, svc)
    run = svc.run("hi")
    assert run["status"] == "done" and run["txns_new"] == 5, run
    before = _journal(app)
    assert before.count("ext_id:hi:401k:") == 5
    assert ledger_balance(app.state.ctx.ledger, LEDGER, "USD") == 13050
    shutil.copyfile(source, folder / "z-copy.csv")
    run = svc.run("hi")
    assert run["status"] == "done" and run["txns_new"] == 0 and run["txns_skipped"] == 5, run
    assert _journal(app) == before
    svc.rebuild_index()
    assert svc.run("hi")["txns_new"] == 0


def test_without_valuation_account_mismatch_is_flagged(app, svc):
    svc.run("hi")
    add_accounts(app.state.ctx, [LEDGER])
    svc.set_link("hi", "401k", ledger_account=LEDGER)
    run = svc.run("hi")
    (s,) = run["accounts"]["accounts"]
    assert s["opening"] == "10000.00" and s["reconciled"] is False and s["delta"] == "1562.50"
    assert "Valuation adjustment" not in _journal(app)


def test_link_validation(app, svc):
    svc.run("hi")
    add_accounts(app.state.ctx, [LEDGER, GAINS])
    with pytest.raises(ApiError, match="not a declared account"):
        svc.set_link("hi", "401k", ledger_account=LEDGER, valuation_account="income:nope")
    with pytest.raises(ApiError, match="must differ"):
        svc.set_link("hi", "401k", ledger_account=LEDGER, valuation_account=LEDGER)
    with pytest.raises(ApiError, match="requires balance checking"):
        svc.set_link("hi", "401k", ledger_account=LEDGER, valuation_account=GAINS, assert_balance=False)
    link = svc.set_link("hi", "401k", ledger_account=LEDGER, valuation_account=GAINS)
    assert link["valuation_account"] == GAINS
    with pytest.raises(ApiError, match="requires balance checking"):
        svc.set_link("hi", "401k", assert_balance=False)  # still set
    assert svc.set_link("hi", "401k", valuation_account="")["valuation_account"] is None
    assert svc.set_link("hi", "401k", assert_balance=False)["assert_balance"] is False


def test_files_api_and_ui(api, svc, inbox):
    r = api.get("/v1/connectors/hi/files")
    assert r.status_code == 200 and sorted(r.json()["files"]) == ["401k"]
    r = api.post(
        "/v1/connectors/hi/accounts/hsa/files", files={"file": ("balances.csv", b"2026-01-31,500\n", "text/csv")}
    )
    assert r.status_code == 201 and r.json() == {"account": "hsa", "name": "balances.csv", "size": 15}
    assert (inbox / "hsa" / "balances.csv").read_bytes() == b"2026-01-31,500\n"
    for account, name in (("../x", "a.csv"), ("hsa", "a.exe"), ("hsa", ".hidden.csv"), ("hsa", "x.csv.tmp")):
        r = api.post(f"/v1/connectors/hi/accounts/{account}/files", files={"file": (name, b"x", "text/csv")})
        assert r.status_code in (404, 422), (account, name, r.status_code)
    r = api.post("/v1/connectors/hi/accounts/hsa/files", files={"file": ("../../a.csv", b"x", "text/csv")})
    assert r.status_code == 201 and r.json()["name"] == "a.csv"  # basename only
    assert [str(p.relative_to(inbox)) for p in inbox.parent.glob("**/a.csv")] == ["hsa/a.csv"]
    r = api.post("/v1/connectors/hi/accounts/hsa/files", files={"file": ("Q1-Export.CSV", b"x", "text/csv")})
    assert r.status_code == 201 and r.json()["name"] == "q1-export.csv"  # lowercased: the connector only reads *.csv
    r = api.post("/v1/connectors/hi/accounts/hsa/files", files={"file": ("Balances.csv", b"2026-02-28,600\n")})
    assert r.status_code == 201 and (inbox / "hsa" / "balances.csv").read_bytes() == b"2026-02-28,600\n"  # replaced
    assert sorted(f.name for f in (inbox / "hsa").iterdir()) == ["a.csv", "balances.csv", "q1-export.csv"]
    r = api.post("/v1/connectors/hi/accounts/hsa/files", files={"file": ("big.csv", b"x" * (10 * 1024 * 1024 + 1))})
    assert r.status_code == 422 and "larger than 10 MB" in r.text

    run = svc.run("hi")
    assert {u["id"] for u in run["accounts"]["unmapped"]} == {"401k", "hsa"}

    # The Feeds page shows the inbox for filedrop feeds and the htmx upload form works.
    r = api.get("/connectors")
    assert r.status_code == 200 and 'id="inbox-hi"' in r.text and "balances.csv" in r.text
    assert "Book market-value changes to" in r.text
    r = api.post(
        "/connectors/hi/files",
        data={"account": "hsa"},
        files={"file": ("contributions.csv", b"date,amount,description\n2026-02-01,100,Payroll\n", "text/csv")},
        headers={"HX-Request": "true"},
    )
    assert r.status_code == 200 and "Saved contributions.csv." in r.text and "contributions.csv" in r.text
    r = api.post("/connectors/hi/files", data={"account": "bad name"}, files={"file": ("x.csv", b"x")})
    assert r.status_code == 200 and "letters, digits" in r.text
    r = api.get("/v1/connectors/strike-nope/files")
    assert r.status_code == 404


def test_secretless_kind_via_cli(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("TALLY_API_TOKEN", "t")
    monkeypatch.setenv("TALLY_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("TALLY_DB", str(tmp_path / "tally.db"))
    monkeypatch.setenv("TALLY_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("TALLY_INBOX_DIR", str(tmp_path / "inbox"))
    monkeypatch.setenv("TALLY_SCHEDULER", "off")
    monkeypatch.setenv("TALLY_TODAY", TODAY.isoformat())
    assert cli.main(["connectors", "add", "sf", "--kind", "simplefin"]) == 2
    assert "--secret is required" in capsys.readouterr().err
    assert cli.main(["connectors", "add", "hi", "--kind", "filedrop", "--name", "Acme Retirement"]) == 0
    assert f"inbox {tmp_path / 'inbox' / 'hi'}" in capsys.readouterr().out
    files = [str(FIXTURES / "k401" / n) for n in ("balances.csv", "contributions.csv", "account.json")]
    assert cli.main(["files", "add", "hi", "401k", *files]) == 0
    assert cli.main(["files", "list", "hi"]) == 0
    out = capsys.readouterr().out
    assert "401k/" in out and "contributions.csv" in out
    assert cli.main(["sync", "run", "hi"]) == 0
    assert "unmapped: Acme Retirement 401(k) [401k] balance 13050.00" in capsys.readouterr().out
    assert cli.main(["connectors", "list"]) == 0
    assert "secret=True" in capsys.readouterr().out


def test_existing_databases_gain_the_new_column(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.executescript(
        "CREATE TABLE account_links (connector_id TEXT NOT NULL, external_id TEXT NOT NULL, ledger_account TEXT, "
        "status TEXT NOT NULL DEFAULT 'unmapped', assert_balance INTEGER NOT NULL DEFAULT 1, history_start TEXT, "
        "first_seen TEXT NOT NULL, last_seen TEXT NOT NULL, PRIMARY KEY (connector_id, external_id));"
        "INSERT INTO account_links VALUES ('c', 'x', NULL, 'unmapped', 1, NULL, 't', 't');"
    )
    old.close()
    db = Database(str(path))
    assert db.one("SELECT valuation_account FROM account_links")["valuation_account"] is None
    Database(str(path)).close()  # idempotent
    db.close()
