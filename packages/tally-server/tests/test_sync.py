"""End-to-end: SimpleFIN fixture -> sync engine -> multi-file hledger journal."""

import copy
import datetime as dt
import json
import threading
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from tally_connectors.simplefin.client import SimpleFinClient
from tally_connectors.simplefin.connector import SimpleFinConnector
from tally_core import Ledger
from tally_server.accounts import add_accounts
from tally_server.app import create_app
from tally_server.deletion import delete_transaction
from tally_server.settings import Settings
from tally_server.sync import journal_delta as jd
from tally_server.sync.journal_delta import ledger_balance

FIXTURE = Path(__file__).resolve().parents[2] / "tally-connectors" / "tests" / "fixtures" / "simplefin_accounts.json"
TOKEN = "t"
TODAY = dt.date(2026, 8, 24)


class FakeBridge:
    """Serves a (mutable) copy of the fixture and records requests."""

    def __init__(self):
        self.data = json.loads(FIXTURE.read_text())
        self.calls = []

    def handler(self, req: httpx.Request):
        self.calls.append(dict(req.url.params.multi_items()))
        return httpx.Response(200, json=self.data)

    def connector(self, connector_id="simplefin"):
        client = SimpleFinClient(
            "https://u:p@bridge.test/simplefin", http=httpx.Client(transport=httpx.MockTransport(self.handler))
        )
        return SimpleFinConnector(connector_id, "unused", client=client)


@pytest.fixture
def bridge():
    return FakeBridge()


@pytest.fixture
def app(tmp_path, bridge):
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
    svc.register(
        "simplefin", display_name="SimpleFIN", connector_id="simplefin", secret="https://u:p@bridge.test/simplefin"
    )
    svc.factories["simplefin"] = bridge.connector
    return app


@pytest.fixture
def svc(app):
    return app.state.ctx.sync


@pytest.fixture
def api(app):
    return TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})


def _link_all(app, svc):
    add_accounts(
        app.state.ctx,
        ["assets:bank:ally-checking", "liabilities:credit-card:amex", "assets:retirement:brokerage-roth"],
    )
    svc.set_link("simplefin", "ACT-ally-checking-1", ledger_account="assets:bank:ally-checking")
    svc.set_link("simplefin", "ACT-amex-blue-9", ledger_account="liabilities:credit-card:amex")
    svc.set_link(
        "simplefin", "ACT-brokerage-roth-3", ledger_account="assets:retirement:brokerage-roth", assert_balance=False
    )


def test_discovery_run_stages_without_writing(app, svc, bridge):
    run = svc.run("simplefin")
    assert run["status"] == "done" and run["txns_new"] == 0
    assert bridge.calls == [{"pending": "1", "balances-only": "1"}]  # no mapped accounts -> balances only
    links = svc.links("simplefin")
    assert {link["status"] for link in links} == {"unmapped"} and len(links) == 3
    assert links[0]["external"]["institution"] in ("Ally Bank", "American Express", "Example Brokerage")
    assert not (app.state.ctx.ledger.journal_dir / "imports").exists()
    assert [u["id"] for u in run["accounts"]["unmapped"]] == ["ACT-ally-checking-1", "ACT-amex-blue-9", "ACT-brokerage-roth-3"]


def test_mapping_validates_declared_accounts(svc, app):
    svc.run("simplefin")
    from tally_server.errors import ApiError

    with pytest.raises(ApiError, match="not a declared account"):
        svc.set_link("simplefin", "ACT-ally-checking-1", ledger_account="assets:bank:typo")
    with pytest.raises(ApiError, match="unknown external account"):
        svc.set_link("simplefin", "nope", ledger_account="assets")


def test_full_sync_is_correct_and_idempotent(app, svc, bridge):
    ledger = app.state.ctx.ledger
    svc.run("simplefin")
    _link_all(app, svc)
    run = svc.run("simplefin")
    assert run["status"] == "done", run
    assert run["txns_new"] == 5 and run["txns_skipped"] == 0
    assert run["window_start"] == "2026-05-26" and run["window_end"] == "2026-08-24"  # today-90 .. today
    # journal content
    jd = ledger.journal_dir
    month = (jd / "imports/simplefin/2026-08.journal").read_text()
    assert "ext_id:simplefin:TRN-1001" in month and "equity:unclassified" in month
    assert "Opening balance: Ally Bank Interest Checking" in month
    assert "TRN-1004" not in month  # pending never written
    assertions = (jd / "imports/simplefin/assertions.journal").read_text()
    assert "assets:bank:ally-checking                $0.00 = $1,234.56" in assertions
    assert "liabilities:credit-card:amex             $0.00 = $-310.40" in assertions
    assert "brokerage-roth" not in assertions  # assert_balance=False
    includes = [x for x in ledger.journal.read_text().splitlines() if x.startswith("include")]
    assert includes[-1] == "include imports/simplefin/assertions.journal"
    # ledger agrees with the bank
    assert ledger_balance(ledger, "assets:bank:ally-checking", "USD") == Decimal("1234.56")
    assert ledger_balance(ledger, "liabilities:credit-card:amex", "USD") == Decimal("-310.40")
    assert ledger.total("equity:unclassified") == round(42.18 + 15.99 - 2500 + 120.40 + 190.00, 2)
    ledger.check()
    acc = {s["external_id"]: s for s in run["accounts"]["accounts"]}
    assert acc["ACT-ally-checking-1"]["reconciled"] is True and acc["ACT-ally-checking-1"]["pending"] == 1
    assert acc["ACT-brokerage-roth-3"]["reconciled"] is None
    # rerun: overlap window, nothing new, nothing changed
    before = {p: p.read_text() for p in jd.rglob("*.journal")}
    run2 = svc.run("simplefin")
    assert run2["txns_new"] == 0 and run2["txns_skipped"] == 5
    assert run2["window_start"] == "2026-08-17"  # last window end - 7 days
    after = {p: p.read_text() for p in jd.rglob("*.journal")}
    assert {k: v for k, v in after.items() if "assertions" not in str(k)} == {
        k: v for k, v in before.items() if "assertions" not in str(k)
    }
    # pending txn is visible on the link
    ally = next(link for link in svc.links("simplefin") if link["external_id"] == "ACT-ally-checking-1")
    assert ally["pending_count"] == 1 and ally["needs_reconciliation"] is False


def test_mismatch_flags_reconciliation_and_drops_assertion(app, svc, bridge):
    ledger = app.state.ctx.ledger
    svc.run("simplefin")
    _link_all(app, svc)
    svc.run("simplefin")
    bridge.data = copy.deepcopy(bridge.data)
    bridge.data["accounts"][0]["balance"] = "1300.00"  # bank moved without a transaction
    run = svc.run("simplefin")
    assert run["status"] == "done"
    ally = next(s for s in run["accounts"]["accounts"] if s["external_id"] == "ACT-ally-checking-1")
    assert ally["reconciled"] is False and ally["delta"] == "65.44"
    link = next(link for link in svc.links("simplefin") if link["external_id"] == "ACT-ally-checking-1")
    assert link["needs_reconciliation"] is True and link["delta"] == "65.44"
    assertions = (ledger.journal_dir / "imports/simplefin/assertions.journal").read_text()
    assert "ally" not in assertions and "amex" in assertions
    ledger.check()
    # a manual fix brings it back
    add_accounts(app.state.ctx, ["income:interest"])
    app.state.ctx.writer.append_transaction(
        "2026-08-23", "Interest", [("assets:bank:ally-checking", "$65.44"), ("income:interest", "")]
    )
    run = svc.run("simplefin")
    ally = next(s for s in run["accounts"]["accounts"] if s["external_id"] == "ACT-ally-checking-1")
    assert ally["reconciled"] is True
    assert "ally-checking" in (ledger.journal_dir / "imports/simplefin/assertions.journal").read_text()


def test_transactions_only_same_date_dividend_keeps_balance_mismatch_visible(app, svc, bridge, api):
    """A same-date dividend must not hide a transactions-only feed's reported balance."""
    fixture = FIXTURE.with_name("simplefin_transactions_only_dividend.json")
    bridge.data = json.loads(fixture.read_text())
    account = "assets:retirement:roth-ira"
    add_accounts(app.state.ctx, [account, "income:dividends"])
    app.state.ctx.writer.append_transaction(
        "2026-08-23", "Earlier dividends", [(account, "$40.00"), ("income:dividends", "")]
    )
    assert svc.run("simplefin")["status"] == "done"  # discovery
    svc.set_link("simplefin", "ACT-retirement-transactions-only", ledger_account=account, assert_balance=True)
    assert "not yet synced" in app.state.ctx.tools.check_book()
    assert not app.state.ctx.tools.check_book().startswith("ERROR:")

    run = svc.run("simplefin")
    assert run["status"] == "done"
    assert run["txns_new"] == 1 and run["txns_skipped"] == 0
    summary = run["accounts"]["accounts"][0]
    assert summary["reconciled"] is False
    assert summary["ledger_balance"] == "43.50"
    assert summary["balance"] == "2000.00"
    assert summary["delta"] == "1956.50"
    link = svc.links("simplefin")[0]
    assert link["needs_reconciliation"] is True and link["delta"] == "1956.50"
    assert "NEEDS RECONCILIATION" in app.state.ctx.tools.refresh_account(account)
    check = app.state.ctx.tools.check_book()
    assert "ERROR: Journal checks passed. Feed balances need reconciliation" in check
    assert "feed reported $2,000.00" in check and "book has $43.50" in check and "$1,956.50" in check
    assert check == api.post("/v1/books/default/tools/check_book", json={}).json()["result"]
    pending = svc.db.execute(
        "INSERT INTO sync_runs(connector_id, started_at, status) VALUES('simplefin', '2026-08-24', 'running')"
    ).lastrowid
    assert "not yet synced" in app.state.ctx.tools.check_book()
    assert not app.state.ctx.tools.check_book().startswith("ERROR:")
    svc.db.execute("UPDATE sync_runs SET status='failed' WHERE id=?", (pending,))
    assert app.state.ctx.tools.check_book().startswith("ERROR:")
    browser = TestClient(app)
    browser.cookies.set("tally_token", TOKEN)
    assert "off by $1,956.50" in browser.get("/b/default/connectors").text
    # Attention with no difference, like a source change waiting for review (#212), isn't an amount.
    svc.db.execute("UPDATE account_state SET delta=NULL WHERE connector_id='simplefin'")
    page = browser.get("/b/default/connectors").text
    assert "needs review" in page and "off by" not in page

    # The tool reads the journal now, not the stale reconciliation delta from the prior run.
    app.state.ctx.writer.append_transaction(
        "2026-08-24", "Record missing transfer", [(account, "$1,956.50"), ("equity:unclassified", "")]
    )
    assert app.state.ctx.tools.check_book().startswith("Book checks passed")


def test_transactions_only_feed_with_check_off_never_claims_reconciled(app, svc, bridge):
    bridge.data = json.loads(FIXTURE.with_name("simplefin_transactions_only_dividend.json").read_text())
    account = "assets:retirement:roth-ira"
    add_accounts(app.state.ctx, [account, "income:dividends"])
    app.state.ctx.writer.append_transaction(
        "2026-08-23", "Earlier dividends", [(account, "$40.00"), ("income:dividends", "")]
    )
    svc.run("simplefin")
    svc.set_link("simplefin", "ACT-retirement-transactions-only", ledger_account=account, assert_balance=False)

    run = svc.run("simplefin")
    summary = run["accounts"]["accounts"][0]
    assert run["txns_new"] == 1 and run["txns_skipped"] == 0
    assert summary["reconciled"] is None and summary["balance_check_off"] is True
    assert summary["ledger_balance"] == "43.50" and summary["delta"] == "1956.50"
    link = svc.links("simplefin")[0]
    assert link["needs_reconciliation"] is False and link["book_balance_at_last_refresh"] == "43.50"
    check = app.state.ctx.tools.check_book()
    assert check.startswith("Book checks passed. WARNING: Feed balances differ where balance is not being checked")
    assert "feed reported $2,000.00" in check and "book has $43.50" in check
    assert "balance checking is off: ledger shows $43.50" in app.state.ctx.tools.refresh_account(account)

    browser = TestClient(app)
    browser.cookies.set("tally_token", TOKEN)
    html = browser.get("/b/default/connectors").text
    assert "balance check off" in html and "Feed reports $2,000.00" in html
    assert "books showed $43.50" in html and "Use Change to turn checking on" in html
    assert 'badge badge-ok">reconciled' not in html
    run_html = browser.get(f"/b/default/sync/runs/{run['id']}/status").text
    assert "Turn on balance checking" in run_html and "books show $43.50" in run_html

    # Turning checking on exposes the same live difference immediately, without waiting for another refresh.
    svc.set_link("simplefin", "ACT-retirement-transactions-only", assert_balance=True)
    assert app.state.ctx.tools.check_book().startswith(
        "ERROR: Journal checks passed. Feed balances need reconciliation"
    )


def test_reconciled_badge_compares_rounded_feed_balance(app, svc):
    svc.run("simplefin")
    _link_all(app, svc)
    svc.run("simplefin")
    external_id = "ACT-ally-checking-1"
    svc.db.execute(
        "UPDATE account_state SET last_balance='1.214', last_asserted_balance='1.21', "
        "last_asserted_date=last_balance_date WHERE connector_id='simplefin' AND external_id=?",
        (external_id,),
    )
    assert (
        next(link for link in svc.links("simplefin") if link["external_id"] == external_id)["last_check_matches_report"]
        is True
    )


def test_dry_run_previews_without_writing(app, svc):
    svc.run("simplefin")
    _link_all(app, svc)
    run = svc.run("simplefin", dry_run=True)
    assert run["dry_run"] and run["txns_new"] == 5 and "TRN-1001" in run["preview"]
    assert not (app.state.ctx.ledger.journal_dir / "imports").exists()
    assert svc.budget_remaining("simplefin") == app.state.ctx.settings.sync_daily_budget - 1  # dry runs don't count


def test_rebuild_index_from_journal(app, svc):
    svc.run("simplefin")
    _link_all(app, svc)
    svc.run("simplefin")
    svc.db.execute("DELETE FROM imported_txns")
    assert svc.rebuild_index() == 6  # 5 txns + ally opening balance (amex opening is exactly 0, so none written)
    run = svc.run("simplefin")
    assert run["txns_new"] == 0 and run["txns_skipped"] == 5


def test_refresh_tool(app, svc):
    tools = app.state.ctx.tools
    assert tools.refresh_account("ally").startswith("ERROR: no accounts are linked")
    svc.run("simplefin")
    _link_all(app, svc)
    out = tools.refresh_account("ally")
    assert out.startswith(
        "assets:bank:ally-checking (Ally Bank Interest Checking): 3 new transaction(s) imported, 1 pending"
    )
    assert "bank balance $1,234.56 as of 2026-08-24; ledger matches the bank" in out
    assert "equity:unclassified" in out
    assert tools.refresh_account("zzz").startswith(
        "ERROR: no linked account matches 'zzz'. Linked accounts: assets:bank:ally-checking"
    )
    out = tools.refresh_account("")
    assert "amex" in out and "brokerage-roth" in out and "0 new" in out
    assert "NET WORTH" in tools.net_worth() and "$1,234.56" in tools.account_balance("ally")


def test_budget_and_concurrency(app, svc):
    app.state.ctx.settings.sync_daily_budget = 1
    svc.run("simplefin")
    from tally_server.errors import ApiError

    with pytest.raises(ApiError) as e:
        svc.run("simplefin")
    assert e.value.status == 429


def test_sync_api(api, app, svc):
    r = api.get("/v1/connectors").json()["connectors"]
    assert r[0]["id"] == "simplefin" and r[0]["has_secret"] and r[0]["last_run"] is None
    r = api.post("/v1/connectors/simplefin/sync", params={"wait": "true"})
    assert r.status_code == 202 and r.json()["status"] == "done"
    accts = api.get("/v1/connectors/simplefin/accounts").json()["accounts"]
    assert len(accts) == 3 and accts[0]["status"] == "unmapped"
    add_accounts(app.state.ctx, ["assets:bank:ally-checking"])
    r = api.put(
        "/v1/connectors/simplefin/accounts/ACT-ally-checking-1/link",
        json={"ledger_account": "assets:bank:ally-checking"},
    )
    assert r.status_code == 200 and r.json()["status"] == "mapped"
    r = api.put("/v1/connectors/simplefin/accounts/ACT-amex-blue-9/link", json={"status": "ignored"})
    assert r.json()["status"] == "ignored"
    run = api.post("/v1/connectors/simplefin/sync", params={"wait": "true"}).json()["run"]
    assert run["txns_new"] == 3
    assert api.get(f"/v1/sync/runs/{run['id']}").json()["status"] == "done"
    assert len(api.get("/v1/sync/runs").json()["runs"]) == 2
    assert api.get("/v1/connectors/nope/accounts").status_code == 404
    assert api.post("/v1/connectors/nope/sync").status_code == 404
    r = api.post("/v1/tools/refresh_account", json={"account": "ally"}).json()["result"]
    assert "0 new transaction(s)" in r


def _late_same_day_txn():
    # posted == balance-date == TODAY: lands on the date of the previous run's balance assertion
    return {
        "id": "TRN-2003",
        "posted": 1787529600,
        "amount": "-23.94",
        "description": "ACME MARKETPLACE",
        "payee": "Acme Marketplace",
        "memo": "",
        "pending": False,
        "transacted_at": 1787529600,
    }


def test_late_same_day_transaction_does_not_wedge_sync(app, svc, bridge):
    """Issue #4: a txn dated on/before the current assertion date must import, not fail the sync forever."""
    ledger = app.state.ctx.ledger
    svc.run("simplefin")
    _link_all(app, svc)
    assert svc.run("simplefin")["status"] == "done"
    assertions_path = ledger.journal_dir / "imports/simplefin/assertions.journal"
    assert "$-310.40" in assertions_path.read_text()
    bridge.data = copy.deepcopy(bridge.data)
    bridge.data["accounts"][1]["transactions"].append(_late_same_day_txn())
    bridge.data["accounts"][1]["balance"] = "-334.34"  # the bank already reflects the late txn
    run = svc.run("simplefin")
    assert run["status"] == "done", run
    assert run["txns_new"] == 1 and run["error"] is None
    amex = next(s for s in run["accounts"]["accounts"] if s["external_id"] == "ACT-amex-blue-9")
    assert amex["reconciled"] is True
    assert "ext_id:simplefin:TRN-2003" in (ledger.journal_dir / "imports/simplefin/2026-08.journal").read_text()
    assertions = assertions_path.read_text()
    assert "$-334.34" in assertions and f"sync_run:{run['id']}" in assertions
    assert ledger_balance(ledger, "liabilities:credit-card:amex", "USD") == Decimal("-334.34")
    ledger.check()
    # the id is in the index: the next run does not re-attempt it
    run = svc.run("simplefin")
    assert run["status"] == "done" and run["txns_new"] == 0 and run["txns_skipped"] == 6


def test_late_transaction_with_stale_bank_balance_flags_reconciliation(app, svc, bridge):
    ledger = app.state.ctx.ledger
    svc.run("simplefin")
    _link_all(app, svc)
    assert svc.run("simplefin")["status"] == "done"
    bridge.data = copy.deepcopy(bridge.data)
    bridge.data["accounts"][1]["transactions"].append(_late_same_day_txn())  # bank balance left at -310.40
    run = svc.run("simplefin")
    assert run["status"] == "done", run
    assert run["txns_new"] == 1
    amex = next(s for s in run["accounts"]["accounts"] if s["external_id"] == "ACT-amex-blue-9")
    assert amex["reconciled"] is False and amex["delta"] == "23.94"
    assertions = (ledger.journal_dir / "imports/simplefin/assertions.journal").read_text()
    assert "amex" not in assertions and "ally" in assertions
    link = next(link for link in svc.links("simplefin") if link["external_id"] == "ACT-amex-blue-9")
    assert link["needs_reconciliation"] is True and link["delta"] == "23.94"
    ledger.check()


def test_failed_assertion_regeneration_rolls_back_the_imports(app, svc, bridge, monkeypatch):
    """Imports and their fresh assertions stand or fall together; a half-applied sync would wedge every connector."""
    ledger = app.state.ctx.ledger
    svc.run("simplefin")
    _link_all(app, svc)
    assert svc.run("simplefin")["status"] == "done"
    bridge.data = copy.deepcopy(bridge.data)
    bridge.data["accounts"][1]["transactions"].append(_late_same_day_txn())
    bridge.data["accounts"][1]["balance"] = "-334.34"
    before = {p: p.read_text() for p in ledger.journal_dir.rglob("*.journal")}

    def boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(jd, "render_assertions", boom)
    run = svc.run("simplefin")
    assert run["status"] == "failed" and "disk full" in run["error"]
    assert {p: p.read_text() for p in ledger.journal_dir.rglob("*.journal")} == before
    assert not svc.db.query("SELECT 1 FROM imported_txns WHERE ext_txn_id='simplefin:TRN-2003'")
    ledger.check()
    monkeypatch.undo()
    run = svc.run("simplefin")
    assert run["status"] == "done" and run["txns_new"] == 1
    ledger.check()


def test_concurrent_connectors_cannot_interleave_imports_and_assertions(app, svc, bridge, monkeypatch):
    """Two connectors with late txns syncing at once: each one's import + assertion refresh is one unit.

    Interleaved, each full check would fail on the *other* connector's stale assertion and both would wedge.
    """
    ledger = app.state.ctx.ledger
    svc.register("simplefin", display_name="Bank 2", connector_id="bank2", secret="https://u:p@bridge.test/simplefin")
    svc.factories["bank2"] = lambda: bridge.connector("bank2")
    svc.run("simplefin")
    svc.run("bank2")
    _link_all(app, svc)
    add_accounts(app.state.ctx, ["assets:bank:two-checking", "liabilities:credit-card:two"])
    svc.set_link("bank2", "ACT-ally-checking-1", ledger_account="assets:bank:two-checking")
    svc.set_link("bank2", "ACT-amex-blue-9", ledger_account="liabilities:credit-card:two")
    assert svc.run("simplefin")["status"] == "done" and svc.run("bank2")["status"] == "done"
    bridge.data = copy.deepcopy(bridge.data)
    bridge.data["accounts"][1]["transactions"].append(_late_same_day_txn())
    bridge.data["accounts"][1]["balance"] = "-334.34"

    # simplefin pauses after its import, inviting bank2 to import in the gap; the journal lock must refuse.
    a_after_import, b_after_import = threading.Event(), threading.Event()
    render = jd.render_assertions

    def hooked(connector_id, assertions, run_id):
        if connector_id == "simplefin":
            a_after_import.set()
            b_after_import.wait(1.0)
        else:
            b_after_import.set()
        return render(connector_id, assertions, run_id)

    monkeypatch.setattr(jd, "render_assertions", hooked)
    runs = {}
    t = threading.Thread(target=lambda: runs.update(a=svc.run("simplefin")))
    t.start()
    assert a_after_import.wait(10)
    runs["b"] = svc.run("bank2")
    t.join(10)
    assert runs["a"]["status"] == "done" and runs["b"]["status"] == "done", runs
    assert runs["a"]["txns_new"] == 1 and runs["b"]["txns_new"] == 1
    for f in ("imports/simplefin/assertions.journal", "imports/bank2/assertions.journal"):
        assert "$-334.34" in (ledger.journal_dir / f).read_text()
    ledger.check()


def test_connector_warnings_are_kept_apart_from_failures(app, svc, bridge):
    """Issue #8: a run that succeeds with caveats is `done` with `warnings`, never a failure-shaped `error`."""
    svc.run("simplefin")
    _link_all(app, svc)
    bridge.data = copy.deepcopy(bridge.data)
    same = "Connection to Ally Bank may need attention"
    bridge.data["errors"] = [same, "Example Brokerage: balance is 3 days old", same]
    run = svc.run("simplefin")
    assert run["status"] == "done" and run["error"] is None, run
    assert run["warnings"] == [same, "Example Brokerage: balance is 3 days old"]  # identical caveats collapse
    assert svc.get_run(run["id"])["warnings"] == run["warnings"]
    assert svc.list_runs(1)[0]["warnings"] == run["warnings"]
    out = svc.refresh_by_account("ally")
    assert f"simplefin: warning: {same}" in out and "ERROR" not in out
    assert "warning: " + same in svc.describe_run(run)
    # a clean run has no warnings at all
    bridge.data["errors"] = []
    run = svc.run("simplefin")
    assert run["status"] == "done" and run["warnings"] == [] and run["error"] is None


def test_auth_required_runs_say_where_to_reauthenticate(app, svc, bridge, api):
    """Issue #10: an "auth required" caveat or failure flags the run and names the connector's re-auth page."""
    from tally_connectors.simplefin.connector import REAUTH_URL
    from tally_server.sync.service import _run_dict

    target = {"service": "SimpleFIN Bridge", "url": REAUTH_URL}
    bridge.data = copy.deepcopy(bridge.data)
    bridge.data["errors"] = ["Auth required for account 'Ally Interest Checking'"]
    run = svc.run("simplefin")
    assert run["status"] == "done" and run["needs_reauth"] is True and run["reauth"] == target
    assert svc.get_run(run["id"])["reauth"] == target and svc.list_runs(1)[0]["reauth"] == target
    assert "ACTION NEEDED: re-authenticate in SimpleFIN Bridge at " + REAUTH_URL in svc.describe_run(run)
    # the API exposes the same flag on the connector's last run and on the run list
    last = api.get("/v1/connectors").json()["connectors"][0]["last_run"]
    assert last["needs_reauth"] is True and last["reauth"] == target
    assert api.get("/v1/sync/runs").json()["runs"][0]["reauth"] == target

    # a non-auth caveat carries no such flag
    bridge.data["errors"] = ["Connection to Ally Bank may need attention"]
    run = svc.run("simplefin")
    assert run["needs_reauth"] is False and run["reauth"] is None

    # the agent-facing refresh text points a person at the fix, for a caveat and for an outright failure
    _link_all(app, svc)
    bridge.data["errors"] = ["Reauth required: Ally Bank"]
    out = svc.refresh_by_account("ally")
    assert f"simplefin: ACTION NEEDED: re-authenticate in SimpleFIN Bridge at {REAUTH_URL}" in out
    svc.db.execute(
        "UPDATE sync_runs SET status='failed', error='SimpleFIN: auth required for every account', warnings=NULL "
        "WHERE id=?",
        (svc.list_runs(1)[0]["id"],),
    )
    failed = svc.list_runs(1)[0]
    assert failed["status"] == "failed" and failed["needs_reauth"] is True and failed["reauth"] == target

    # a run whose connector kind has no re-auth page still says a person must act, without a destination
    bare = _run_dict(
        {"status": "failed", "error": "auth required", "warnings": None, "accounts_json": None, "dry_run": 0}
    )
    assert bare["needs_reauth"] is True and bare["reauth"] is None


def test_legacy_done_runs_read_their_error_column_as_warnings(svc):
    """Runs recorded before the warnings column existed kept caveats in `error`; they must not read as failures."""
    from tally_server.sync.service import _run_dict

    legacy = "dep-1: no settlement date available; folded into the opening balance; dep-2: no settlement date"
    svc.db.execute(
        "INSERT INTO sync_runs(connector_id, started_at, status, error) VALUES(?,?,?,?)",
        ("simplefin", "2026-08-01T00:00:00Z", "done", legacy),
    )
    run = svc.list_runs(1)[0]
    assert run["error"] is None and run["warnings"] == [legacy]
    failed = _run_dict({"status": "failed", "error": "boom", "warnings": None, "accounts_json": None, "dry_run": 0})
    assert failed["error"] == "boom" and failed["warnings"] == []


ALLY = "assets:bank:ally-checking"


@pytest.fixture
def ledger(app):
    return app.state.ctx.ledger


def _assertions(ledger) -> str:
    path = ledger.journal_dir / "imports/simplefin/assertions.journal"
    return path.read_text() if path.exists() else ""


def _ally(run) -> dict:
    return next(s for s in run["accounts"]["accounts"] if s["external_id"] == "ACT-ally-checking-1")


def _groups(run, code=jd.UNDATED_BALANCE_CODE) -> list[dict]:
    return [g for g in run["warning_groups"] if g["code"] == code and g["items"]]


def test_undated_balance_imports_rows_without_an_assertion_until_a_date_returns(app, svc, bridge, ledger):
    reported = bridge.data["accounts"][0].pop("balance-date")
    svc.run("simplefin")
    _link_all(app, svc)
    run = svc.run("simplefin")
    assert run["status"] == "done" and run["txns_new"] == 5
    assert "TRN-1001" in (ledger.journal_dir / "imports/simplefin/2026-08.journal").read_text()
    assert "ally-checking" not in _assertions(ledger) and "amex" in _assertions(ledger)
    assert _ally(run)["balance_unverified"] is True and "reconciled" not in _ally(run)
    assert [g["external_account_id"] for g in _groups(run)] == ["ACT-ally-checking-1"]
    assert not app.state.ctx.tools.check_book().startswith("ERROR")

    # An old figure with no date can't be told from a real difference, so it warns rather than failing the book.
    bridge.data["accounts"][0]["balance"] = "1000.00"
    run = svc.run("simplefin")
    assert _ally(run)["delta"] == "-234.56" and "ally-checking" not in _assertions(ledger)
    link = next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["needs_reconciliation"] is False
    check = app.state.ctx.tools.check_book()
    assert not check.startswith("ERROR") and "the feed gave no date for this balance" in check

    bridge.data["accounts"][0].update({"balance": "1234.56", "balance-date": reported})
    run = svc.run("simplefin")
    assert _ally(run)["reconciled"] is True and "balance_unverified" not in _ally(run)
    assert "assets:bank:ally-checking                $0.00 = $1,234.56" in _assertions(ledger)
    assert not _groups(run)
    ledger.check()
    check = app.state.ctx.tools.check_book()
    assert not check.startswith("ERROR") and "ally-checking" not in check


def _first_sync_undated(app, svc, bridge, balance):
    account = bridge.data["accounts"][0]
    reported = account.pop("balance-date")
    account["balance"] = balance
    svc.run("simplefin")
    _link_all(app, svc)
    return account, reported, svc.run("simplefin")


def _opening_flag(app):
    row = app.state.ctx.db.one("SELECT opening_undated FROM account_state WHERE external_id='ACT-ally-checking-1'")
    return row["opening_undated"]


def test_undated_first_sync_seeds_an_opening_that_a_later_dated_balance_contradicts(app, svc, bridge, ledger, api):
    account, reported, run = _first_sync_undated(app, svc, bridge, "1000.00")
    assert _ally(run)["opening_undated"] is True and _opening_flag(app)
    assert "opening balance not confirmed" in svc.describe_run(run)
    assert any("Opening balance" in p.read_text() for p in (ledger.journal_dir / "imports/simplefin").glob("*.journal"))
    tools = app.state.ctx.tools
    check = tools.check_book()
    assert not check.startswith("ERROR") and "opening balance came from a feed balance with no date" in check

    # Still undated: the flag doesn't depend on the run that wrote the opening.
    run = svc.run("simplefin")
    assert _ally(run)["opening_undated"] is True and _opening_flag(app)

    # The source now dates a different figure. The opening stays, and the difference says where it may come from.
    account.update({"balance": "1234.56", "balance-date": reported})
    run = svc.run("simplefin")
    summary = _ally(run)
    assert summary["reconciled"] is False and summary["delta"] == "234.56" and summary["opening_undated"] is True
    assert _opening_flag(app)
    check = tools.check_book()
    assert check.startswith("ERROR") and "difference $234.56" in check and "no date" in check
    out = tools.refresh_account("ally")
    assert "OPENING BALANCE NOT CONFIRMED" in out and "NEEDS RECONCILIATION" in out

    # Correcting the book lets the next dated balance confirm it, and the flag goes.
    add_accounts(app.state.ctx, ["equity:correction"])
    app.state.ctx.writer.append_transaction(
        "2026-07-01", "Correct opening", [(ALLY, "$234.56"), ("equity:correction", "")]
    )
    run = svc.run("simplefin")
    assert _ally(run)["reconciled"] is True and "opening_undated" not in _ally(run)
    assert _opening_flag(app) is None
    assert "no date" not in tools.check_book() and "OPENING" not in tools.refresh_account("ally")


def test_book_check_holds_the_opening_warning_while_a_refresh_is_running(app, svc, bridge):
    _first_sync_undated(app, svc, bridge, "1000.00")
    app.state.ctx.db.execute(
        "INSERT INTO sync_runs(connector_id,started_at,status) VALUES('simplefin','2026-07-01','running')"
    )
    assert "no date" not in app.state.ctx.tools.check_book()


def test_a_dated_balance_matching_an_undated_opening_confirms_it(app, svc, bridge):
    account, reported, _ = _first_sync_undated(app, svc, bridge, "1234.56")
    account["balance-date"] = reported
    run = svc.run("simplefin")
    assert _ally(run)["reconciled"] is True and "opening_undated" not in _ally(run)
    assert _opening_flag(app) is None and "no date" not in app.state.ctx.tools.check_book()
    # Losing the date again doesn't bring the flag back: the opening was confirmed.
    account.pop("balance-date")
    assert "opening_undated" not in _ally(svc.run("simplefin")) and _opening_flag(app) is None


def test_an_undated_run_clears_the_flag_once_the_last_dated_balance_holds(app, svc, bridge):
    account, reported, _ = _first_sync_undated(app, svc, bridge, "1000.00")
    account.update({"balance": "1234.56", "balance-date": reported})
    svc.run("simplefin")
    add_accounts(app.state.ctx, ["equity:correction"])
    app.state.ctx.writer.append_transaction(
        "2026-07-01", "Correct opening", [(ALLY, "$234.56"), ("equity:correction", "")]
    )
    account.pop("balance-date")
    run = svc.run("simplefin")
    assert "opening_undated" not in _ally(run) and "dated_check" not in _ally(run) and _opening_flag(app) is None


def test_a_dated_first_sync_never_flags_the_opening(app, svc, bridge):
    svc.run("simplefin")
    _link_all(app, svc)
    assert "opening_undated" not in _ally(svc.run("simplefin")) and not _opening_flag(app)


def test_a_dated_balance_older_than_the_opening_does_not_confirm_it(app, svc, bridge, ledger):
    account, reported, _ = _first_sync_undated(app, svc, bridge, "1000.00")
    opening = _opening_flag(app)
    before = dt.date.fromisoformat(opening) - dt.timedelta(days=1)
    stamp = int(dt.datetime(before.year, before.month, before.day, tzinfo=dt.UTC).timestamp())
    # The empty book agrees with a zero that far back, which is true and says nothing about the opening.
    account.update({"balance": "0", "balance-date": stamp})
    run = svc.run("simplefin")
    assert _ally(run)["reconciled"] is True and _ally(run)["opening_undated"] is True
    assert _opening_flag(app) == opening

    # Checked again on an undated run, that same balance still holds and still doesn't confirm it.
    account.pop("balance-date")
    account["balance"] = "1000.00"
    run = svc.run("simplefin")
    assert _ally(run)["opening_undated"] is True and _opening_flag(app) == opening
    assert "no date" in app.state.ctx.tools.check_book()


@pytest.mark.parametrize("retained", [False, True])
def test_a_balance_older_than_an_edited_opening_does_not_confirm_it(app, svc, bridge, retained):
    account, _, _ = _first_sync_undated(app, svc, bridge, "1000.00")
    stored = dt.date.fromisoformat(_opening_flag(app))
    tools = app.state.ctx.tools
    oid = "simplefin:opening:ACT-ally-checking-1"
    found = json.loads(tools.inspect_transactions(ext_id=oid))
    moved = found["transactions"][0]["journal_entry"].replace(stored.isoformat(), str(stored + dt.timedelta(days=1)), 1)
    assert not tools.update_transaction(
        expected_revision=found["revision"], ext_id=oid, journal_entry=moved
    ).startswith("ERROR")

    stamp = int(dt.datetime(stored.year, stored.month, stored.day, tzinfo=dt.UTC).timestamp())
    account.update({"balance": "0", "balance-date": stamp})
    if retained:
        svc.set_link("simplefin", "ACT-ally-checking-1", assert_balance=False)
        svc.run("simplefin")
        account.pop("balance-date")
        account["balance"] = "1000.00"
        svc.set_link("simplefin", "ACT-ally-checking-1", assert_balance=True)
    run = svc.run("simplefin")
    assert run["status"] == "done" and _ally(run)["opening_undated"] is True and _opening_flag(app)
    assert "no date" in tools.check_book()


@pytest.mark.parametrize("retained", [False, True])
def test_a_balance_older_than_the_openings_posting_date_does_not_confirm_it(app, svc, bridge, retained):
    account, _, _ = _first_sync_undated(app, svc, bridge, "1000.00")
    stored = dt.date.fromisoformat(_opening_flag(app))
    later = stored + dt.timedelta(days=1)
    tools = app.state.ctx.tools
    oid = "simplefin:opening:ACT-ally-checking-1"
    found = json.loads(tools.inspect_transactions(ext_id=oid))
    entry = found["transactions"][0]["journal_entry"]
    # The header keeps its date, and the cash moves a day later: that is what a balance has to cover.
    moved = "\n".join(f"{line}  ; date:{later}" if ALLY in line else line for line in entry.splitlines()) + "\n"
    assert not tools.update_transaction(
        expected_revision=found["revision"], ext_id=oid, journal_entry=moved
    ).startswith("ERROR")

    # True of the book on that date, and it leaves out the opening's cash.
    ledger = app.state.ctx.ledger
    final = ledger_balance(ledger, ALLY, "USD")
    assert ledger_balance(ledger, ALLY, "USD", as_of=stored) != ledger_balance(ledger, ALLY, "USD", as_of=later)
    account.update(
        {
            "balance": str(ledger_balance(ledger, ALLY, "USD", as_of=stored)),
            "balance-date": int(dt.datetime(stored.year, stored.month, stored.day, tzinfo=dt.UTC).timestamp()),
        }
    )
    if retained:
        svc.set_link("simplefin", "ACT-ally-checking-1", assert_balance=False)
        svc.run("simplefin")
        account.pop("balance-date")
        account["balance"] = str(final)
        svc.set_link("simplefin", "ACT-ally-checking-1", assert_balance=True)
    run = svc.run("simplefin")
    # The balance agreed, so only its date keeps the warning.
    assert run["status"] == "done" and "dated_check" not in _ally(run) and "delta" not in _ally(run)
    assert _ally(run)["opening_undated"] is True and _opening_flag(app)
    assert "no date" in tools.check_book()

    # A balance on the posting's own date does cover it.
    account.update(
        {
            "balance": str(ledger_balance(ledger, ALLY, "USD", as_of=later)),
            "balance-date": int(dt.datetime(later.year, later.month, later.day, tzinfo=dt.UTC).timestamp()),
        }
    )
    assert "opening_undated" not in _ally(svc.run("simplefin")) and _opening_flag(app) is None


def test_an_opening_moved_off_the_account_keeps_its_stored_date(app, svc, bridge):
    account, _, _ = _first_sync_undated(app, svc, bridge, "1000.00")
    stored = _opening_flag(app)
    before = dt.date.fromisoformat(stored) - dt.timedelta(days=1)
    add_accounts(app.state.ctx, ["assets:bank:elsewhere"])
    tools = app.state.ctx.tools
    oid = "simplefin:opening:ACT-ally-checking-1"
    found = json.loads(tools.inspect_transactions(ext_id=oid))
    moved = found["transactions"][0]["journal_entry"].replace(ALLY, "assets:bank:elsewhere")
    assert not tools.update_transaction(
        expected_revision=found["revision"], ext_id=oid, journal_entry=moved
    ).startswith("ERROR")

    account.update(
        {
            "balance": str(ledger_balance(app.state.ctx.ledger, ALLY, "USD", as_of=before)),
            "balance-date": int(dt.datetime(before.year, before.month, before.day, tzinfo=dt.UTC).timestamp()),
        }
    )
    run = svc.run("simplefin")
    assert run["status"] == "done" and "delta" not in _ally(run)
    assert _ally(run)["opening_undated"] is True and _opening_flag(app) == stored


def test_an_openings_effect_date_is_its_last_posting_on_that_account(tmp_path):
    book = tmp_path / "main.journal"
    book.write_text(
        "2026-11-02 Opening  ; ext_id:simplefin:opening:A-1\n"
        "    assets:a  $1  ; date:2026-11-03\n"
        "    assets:a  $1\n"
        "    assets:zero  $0  ; date:2026-11-04\n"
        "    equity:opening  $-2  ; date:2026-11-05\n"
    )
    ledger = Ledger(book)
    assert jd.opening_effect_date(ledger, "simplefin:opening:A-1", "assets:a") == "2026-11-03"
    assert jd.opening_effect_date(ledger, "simplefin:opening:A-1", "assets:zero") == "2026-11-04"
    assert jd.opening_effect_date(ledger, "simplefin:opening:A-1", "assets:b") is None
    assert jd.opening_effect_date(ledger, "simplefin:opening:B-1", "assets:a") is None


def test_an_opening_edited_to_an_earlier_date_is_confirmed_from_there(app, svc, bridge):
    account, _, _ = _first_sync_undated(app, svc, bridge, "1000.00")
    stored = dt.date.fromisoformat(_opening_flag(app))
    earlier = stored - dt.timedelta(days=3)
    tools = app.state.ctx.tools
    oid = "simplefin:opening:ACT-ally-checking-1"
    found = json.loads(tools.inspect_transactions(ext_id=oid))
    entry = found["transactions"][0]["journal_entry"]
    booked = next(t for t in app.state.ctx.ledger.transactions("tag:ext_id") if t.tags["ext_id"] == oid)
    assert not tools.update_transaction(
        expected_revision=found["revision"],
        ext_id=oid,
        journal_entry=entry.replace(stored.isoformat(), str(earlier), 1),
    ).startswith("ERROR")

    stamp = int(dt.datetime(earlier.year, earlier.month, earlier.day, tzinfo=dt.UTC).timestamp())
    account.update({"balance": str(booked.postings[0].amounts[0].quantity), "balance-date": stamp})
    assert "opening_undated" not in _ally(svc.run("simplefin")) and _opening_flag(app) is None


def test_a_dated_balance_on_the_opening_date_confirms_it(app, svc, bridge):
    account, _, _ = _first_sync_undated(app, svc, bridge, "1000.00")
    opening = dt.date.fromisoformat(_opening_flag(app))
    stamp = int(dt.datetime(opening.year, opening.month, opening.day, tzinfo=dt.UTC).timestamp())
    booked = next(
        t.postings[0].amounts[0].quantity
        for t in app.state.ctx.ledger.transactions("tag:ext_id")
        if ":opening:ACT-ally" in t.tags["ext_id"]
    )
    account.update({"balance": str(booked), "balance-date": stamp})
    assert "opening_undated" not in _ally(svc.run("simplefin")) and _opening_flag(app) is None


def test_the_flag_survives_a_failure_after_the_opening_is_committed(app, svc, bridge, monkeypatch):
    account = bridge.data["accounts"][0]
    account.pop("balance-date")
    account["balance"] = "1000.00"
    svc.run("simplefin")
    _link_all(app, svc)

    def fail(*_, **__):
        raise OSError("after the journal commit")

    monkeypatch.setattr(svc, "_set_state", fail)
    assert svc.run("simplefin")["status"] == "failed"
    monkeypatch.undo()
    assert any(":opening:ACT-ally" in t.tags["ext_id"] for t in app.state.ctx.ledger.transactions("tag:ext_id"))
    assert _opening_flag(app)

    svc.recover_ownership()
    run = svc.run("simplefin")
    assert run["status"] == "done" and run["txns_new"] == 0 and _ally(run)["opening_undated"] is True
    assert "no date" in app.state.ctx.tools.check_book()


def test_a_rejected_write_leaves_no_flag_for_an_opening_that_never_landed(app, svc, bridge, ledger, monkeypatch):
    account = bridge.data["accounts"][0]
    account.pop("balance-date")
    svc.run("simplefin")
    _link_all(app, svc)

    def fail(*_, **__):
        raise OSError("rejected")

    monkeypatch.setattr(jd, "render_assertions", fail)
    assert svc.run("simplefin")["status"] == "failed"
    assert not [t for t in ledger.transactions("tag:ext_id") if ":opening:ACT-ally" in t.tags["ext_id"]]
    assert _opening_flag(app) is None


def test_a_dated_seed_replaces_the_flag_a_crashed_run_left(app, svc, bridge):
    svc.run("simplefin")
    _link_all(app, svc)
    # An undated run committed its flag, then died before the journal write.
    app.state.ctx.db.execute(
        "UPDATE account_state SET opening_undated='2026-01-01' WHERE external_id='ACT-ally-checking-1'"
    )
    run = svc.run("simplefin")
    assert "opening_undated" not in _ally(run) and _opening_flag(app) is None


def test_recovery_drops_the_flag_of_an_opening_that_never_landed(app, svc, bridge):
    svc.run("simplefin")
    _link_all(app, svc)
    # A crash between committing the flag and writing the journal: the next run may not seed an opening at all.
    app.state.ctx.db.execute(
        "UPDATE account_state SET opening_undated='2026-01-01' WHERE external_id='ACT-ally-checking-1'"
    )
    svc.recover_ownership()
    assert _opening_flag(app) is None


def test_a_dated_seed_that_disagrees_is_a_difference_not_an_undated_opening(app, svc, bridge):
    svc.run("simplefin")
    _link_all(app, svc)
    # These cancel out, so the opening is still seeded, and the earlier one puts the book $10 off at the balance date.
    app.state.ctx.writer.append_transaction("2026-08-01", "Earlier", [(ALLY, "$10"), ("equity:unclassified", "")])
    app.state.ctx.writer.append_transaction("2026-08-25", "Later", [(ALLY, "$-10"), ("equity:unclassified", "")])
    summary = _ally(svc.run("simplefin"))
    assert summary["opening"] is not None and summary["delta"] == "-10.00"
    assert "opening_undated" not in summary and _opening_flag(app) is None


def test_undated_first_sync_with_the_balance_check_off_flags_nothing(app, svc, bridge, ledger):
    account = bridge.data["accounts"][0]
    account.pop("balance-date")
    svc.run("simplefin")
    _link_all(app, svc)
    svc.set_link("simplefin", "ACT-ally-checking-1", assert_balance=False)
    assert "opening_undated" not in _ally(svc.run("simplefin")) and not _opening_flag(app)


def test_the_run_page_says_the_opening_is_not_confirmed(app, svc, bridge, api):
    _, _, run = _first_sync_undated(app, svc, bridge, "1000.00")
    page = api.get(f"/b/default/sync/runs/{run['id']}/status").text
    assert "opening balance not confirmed" in page


def test_undated_run_keeps_the_last_dated_assertion(app, svc, bridge, ledger):
    svc.run("simplefin")
    _link_all(app, svc)
    svc.run("simplefin")
    dated = _assertions(ledger)
    assert "assets:bank:ally-checking                $0.00 = $1,234.56" in dated

    account = bridge.data["accounts"][0]
    account.pop("balance-date")
    account["balance"] = "9999.99"
    run = svc.run("simplefin")
    assert run["status"] == "done"
    assert "assets:bank:ally-checking                $0.00 = $1,234.56" in _assertions(ledger)
    assert "9,999.99" not in _assertions(ledger)
    link = next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["last_asserted_balance"] == "1234.56" and link["needs_reconciliation"] is False
    ledger.check()


def test_undated_run_does_not_clear_a_dated_mismatch(app, svc, bridge):
    svc.run("simplefin")
    _link_all(app, svc)
    svc.run("simplefin")
    account = bridge.data["accounts"][0]
    account["balance"] = "1300.00"
    assert _ally(svc.run("simplefin"))["delta"] == "65.44"

    account.pop("balance-date")
    run = svc.run("simplefin")
    assert _ally(run)["dated_check"]["delta"] == "65.44"
    link = next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["needs_reconciliation"] is True and link["delta"] == "65.44"


def _late_row_undated_run(app, svc, bridge, balance):
    svc.run("simplefin")
    _link_all(app, svc)
    svc.run("simplefin")
    account = bridge.data["accounts"][0]
    account.pop("balance-date")
    account["balance"] = balance
    account["transactions"].append({**account["transactions"][0], "id": "TRN-LATE", "amount": "-5.00"})
    return svc.run("simplefin")


@pytest.mark.parametrize("balance", ["1229.56", "9999.99"])
def test_undated_run_reports_a_broken_dated_check_apart_from_the_new_figure(app, svc, bridge, ledger, api, balance):
    run = _late_row_undated_run(app, svc, bridge, balance)
    assert run["status"] == "done" and run["txns_new"] == 1
    assert "ally-checking" not in _assertions(ledger)
    assert "reconciled" not in _ally(run)
    assert _ally(run)["dated_check"] == {
        "date": "2026-08-24",
        "balance": "1234.56",
        "ledger_balance": "1229.56",
        "delta": "5.00",
    }
    link = next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["needs_reconciliation"] is True and link["delta"] == "5.00"
    assert "book_balance_at_last_refresh" not in link
    ledger.check()

    # The dated difference fails the book whatever the undated figure says; only a differing figure adds a warning.
    check = app.state.ctx.tools.check_book()
    assert check.startswith("ERROR")
    assert "feed reported $1,234.56 at 2026-08-24, book has $1,229.56 (difference $5.00)" in check
    assert ("the feed gave no date for this balance" in check) == (balance == "9999.99")

    text = app.state.ctx.tools.refresh_account(ALLY)
    assert "reports $1,229.56 (difference" not in text
    assert "on 2026-08-24 ledger shows $1,229.56, bank reported $1,234.56 (difference $5.00)" in text

    page = api.get(f"/b/default/sync/runs/{run['id']}/status").text
    assert "off by $5.00 on 2026-08-24" in page
    assert "Feed reported $1,234.56 on 2026-08-24; books show $1,229.56 for that day." in page


def test_undated_figure_matching_the_book_does_not_hide_a_dated_mismatch(app, svc, bridge, ledger):
    svc.run("simplefin")
    _link_all(app, svc)
    svc.run("simplefin")
    account = bridge.data["accounts"][0]
    account["balance"] = "1300.00"
    assert _ally(svc.run("simplefin"))["delta"] == "65.44"

    account.pop("balance-date")
    account["balance"] = "1234.56"
    run = svc.run("simplefin")
    assert "delta" not in _ally(run)
    assert _ally(run)["dated_check"]["balance"] == "1300.00"
    check = app.state.ctx.tools.check_book()
    assert check.startswith("ERROR") and "feed reported $1,300.00 at 2026-08-24" in check

    # Fixing the book against the dated figure clears the error and the check returns, still with no date.
    add_accounts(app.state.ctx, ["income:interest"])
    app.state.ctx.writer.append_transaction("2026-08-23", "Interest", [(ALLY, "$65.44"), ("income:interest", "")])
    assert "feed reported $1,300.00" not in app.state.ctx.tools.check_book()
    run = svc.run("simplefin")
    assert "dated_check" not in _ally(run)
    assert "$0.00 = $1,300.00" in _assertions(ledger)
    link = next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["needs_reconciliation"] is False


def test_undated_mismatch_with_no_dated_evidence_stays_visible(app, svc, bridge):
    svc.run("simplefin")
    _link_all(app, svc)
    bridge.data["accounts"][0].pop("balance-date")
    svc.run("simplefin")
    app.state.ctx.db.execute(
        "UPDATE account_state SET needs_reconciliation=1, delta='7.00' WHERE external_id='ACT-ally-checking-1'"
    )
    assert "an earlier feed balance differed from the book by $7.00" in app.state.ctx.tools.check_book()


def test_deleting_after_an_undated_run_regenerates_only_the_dated_assertion(app, svc, bridge, ledger):
    svc.run("simplefin")
    _link_all(app, svc)
    svc.run("simplefin")
    amex = next(a for a in bridge.data["accounts"] if a["id"] == "ACT-amex-blue-9")
    amex.pop("balance-date")
    account = bridge.data["accounts"][0]
    account.pop("balance-date")
    account["balance"] = "9999.99"
    svc.run("simplefin")
    before = _assertions(ledger)
    assert "$0.00 = $1,234.56" in before

    # Delete an Amex row so regeneration has to walk the undated Ally link too.
    inspected = json.loads(app.state.ctx.tools.inspect_transactions("Kroger"))
    delete_transaction(svc, inspected["transactions"][0]["transaction_id"], inspected["revision"])
    after = _assertions(ledger)
    assert "$0.00 = $1,234.56" in after and "9,999.99" not in after


def test_undated_balance_books_no_valuation_adjustment(app, svc, bridge, ledger):
    svc.run("simplefin")
    _link_all(app, svc)
    add_accounts(app.state.ctx, ["income:unrealized"])
    svc.set_link("simplefin", "ACT-ally-checking-1", ledger_account=ALLY, valuation_account="income:unrealized")
    svc.run("simplefin")
    account = bridge.data["accounts"][0]
    account.pop("balance-date")
    account["balance"] = "2000.00"
    run = svc.run("simplefin")
    assert run["status"] == "done"
    assert "Valuation adjustment" not in "".join(
        p.read_text() for p in (ledger.journal_dir / "imports/simplefin").glob("*.journal")
    )
    assert ledger_balance(ledger, ALLY, "USD") == Decimal("1234.56")


def test_undated_mismatch_when_balance_check_is_off_is_unchanged(app, svc, bridge):
    svc.run("simplefin")
    _link_all(app, svc)
    roth = next(a for a in bridge.data["accounts"] if a["id"] == "ACT-brokerage-roth-3")
    roth.pop("balance-date")
    run = svc.run("simplefin")
    summary = next(s for s in run["accounts"]["accounts"] if s["external_id"] == "ACT-brokerage-roth-3")
    assert summary["balance_check_off"] is True and "balance_unverified" not in summary
    assert not _groups(run)
