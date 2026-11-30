"""End-to-end: recorded Bitcoin Core responses -> sync engine -> BTC journal entries with separate fee postings."""

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from tally_connectors.bitcoin.client import BitcoinRpc
from tally_connectors.bitcoin.connector import BitcoinConnector
from tally_server.accounts import add_accounts
from tally_server.app import create_app
from tally_server.operational_tools import OperationalTools
from tally_server.settings import Settings
from tally_server.sync.journal_delta import ledger_balance

FIXTURES = Path(__file__).resolve().parents[2] / "tally-connectors" / "tests" / "fixtures"
TODAY = dt.date(2026, 8, 24)
WALLET = "tally-test"
DESCRIPTORS = [
    d["desc"] for d in json.loads((FIXTURES / "bitcoin_listdescriptors.json").read_text())["result"]["descriptors"]
]
CONFIG = {
    "rpc_url": "http://node.test:8332",
    "wallet": WALLET,
    "name": "Cold storage",
    "descriptors": DESCRIPTORS,
    "imported": True,
}
SEND = "cfb13783b44de1f7e0352cab2ae6ed758f6ca715a79a585263d83653e21a4e8d"


class FakeNode:
    def __init__(self, overrides: dict | None = None):
        self.overrides = overrides or {}
        self.calls: list[str] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        self.calls.append(body["method"])
        name = self.overrides.get(body["method"]) or f"bitcoin_{body['method']}.json"
        path = FIXTURES / name
        if not path.exists():
            return httpx.Response(200, json={"jsonrpc": "2.0", "id": body["id"], "result": None, "error": None})
        payload = json.loads(path.read_bytes())
        payload["id"] = body["id"]
        return httpx.Response(200, json=payload)

    def connector(self, connector_id="cold", config=None):
        rpc = BitcoinRpc(
            "http://node.test:8332", ("t", "t"), http=httpx.Client(transport=httpx.MockTransport(self.handler))
        )
        return BitcoinConnector(connector_id, "unused", config or CONFIG, client=rpc)


@pytest.fixture
def node():
    return FakeNode()


@pytest.fixture
def app(tmp_path, node):
    s = Settings(
        token="t",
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
    svc.register("bitcoin", display_name="Cold storage", connector_id="cold", secret="t:t", config=CONFIG)
    svc.factories["cold"] = node.connector
    return app


@pytest.fixture
def svc(app):
    return app.state.ctx.sync


def test_discovery_stages_one_wallet_account(app, svc, node):
    run = svc.run("cold")
    assert run["status"] == "done" and run["txns_new"] == 0, run
    assert "listsinceblock" in node.calls  # balances-only still needs the history for a consistent balance
    (link,) = svc.links("cold")
    assert link["external_id"] == "wallet" and link["external"]["institution"] == "Bitcoin"
    assert link["external"]["currency"] == "BTC" and link["external"]["balance"] == "0.33991934"


def test_completed_empty_rescan_warns_in_run_and_feed_ui(app, svc, node):
    node.overrides.update(
        getbalances="bitcoin_zero_getbalances.json", listsinceblock="bitcoin_zero_listsinceblock.json"
    )
    run = svc.run("cold")
    assert run["status"] == "done" and run["txns_new"] == 0
    (group,) = run["warning_groups"]
    assert group["code"] == "bitcoin_zero_history"
    assert group["external_account_id"] == "wallet"
    assert "account-level xpubs" in group["message"]
    assert "nested versus native SegWit" in group["message"]
    assert "birthday" in group["message"]
    assert "public descriptors (paste in the browser or use CLI: --descriptor)" in group["message"]
    page = TestClient(app, headers={"Authorization": "Bearer t"}).get("/b/default/connectors")
    assert page.status_code == 200
    assert "Bitcoin wallet history is empty" in page.text
    node.overrides.clear()
    recovered = svc.run("cold")
    assert recovered["warning_groups"] == []


def test_existing_wallet_without_tally_rescan_does_not_get_zero_history_warning(node):
    node.overrides.update(
        getbalances="bitcoin_zero_getbalances.json", listsinceblock="bitcoin_zero_listsinceblock.json"
    )
    snapshot = node.connector(config={**CONFIG, "descriptors": [], "imported": True}).fetch()
    assert snapshot.warnings == []


def test_sync_writes_amounts_and_fees_as_separate_entries(app, svc):
    ledger = app.state.ctx.ledger
    svc.run("cold")
    add_accounts(app.state.ctx, ["assets:bitcoin:cold"])
    svc.set_link("cold", "wallet", ledger_account="assets:bitcoin:cold")
    run = svc.run("cold")
    assert run["status"] == "done", run
    assert run["txns_new"] == 9  # 1 receive + 3 sends + 3 fees + 2 consolidation fees; pending stay staged
    assert not run["error"]
    (summary,) = run["accounts"]["accounts"]
    assert summary["pending"] == 3  # immature coinbase, unconfirmed send + its fee

    aug = (ledger.journal_dir / "imports/cold/2026-08.journal").read_text()
    assert f"ext_id:cold:tx:{SEND}," in aug and f"ext_id:cold:tx:{SEND}:fee," in aug
    assert "Sent bitcoin" in aug and "-0.10000000 BTC" in aug
    assert "Network fee" in aug and "-0.00001410 BTC" in aug
    assert "Network fee (consolidation)" in aug
    assert f"; memo: txid {SEND}; to bcrt1q" in aug
    assert "Opening balance" not in aug  # full history: the ledger already equals the wallet
    assert "Coinbase reward" not in aug and "8257ec5834" not in aug  # pending never written
    assert not (ledger.journal_dir / "imports/cold/2026-07.journal").exists()

    assertions = (ledger.journal_dir / "imports/cold/assertions.journal").read_text()
    assert "Balance check: Bitcoin Cold storage" in assertions and "= 0.33991934 BTC" in assertions
    assert ledger_balance(ledger, "assets:bitcoin:cold", "BTC") == Decimal("0.33991934")
    ledger.check()
    acc = {s["external_id"]: s for s in run["accounts"]["accounts"]}
    assert acc["wallet"]["reconciled"] is True and acc["wallet"]["currency"] == "BTC"

    before = {p: p.read_text() for p in ledger.journal_dir.rglob("*.journal")}
    run2 = svc.run("cold")
    assert run2["txns_new"] == 0 and run2["txns_skipped"] == 9
    after = {p: p.read_text() for p in ledger.journal_dir.rglob("*.journal")}
    assert {k: v for k, v in after.items() if "assertions" not in str(k)} == {
        k: v for k, v in before.items() if "assertions" not in str(k)
    }


def test_history_start_folds_older_activity_into_the_opening_balance(app, svc):
    ledger = app.state.ctx.ledger
    svc.run("cold")
    add_accounts(app.state.ctx, ["assets:bitcoin:cold"])
    svc.set_link("cold", "wallet", ledger_account="assets:bitcoin:cold", history_start="2026-08-10")
    run = svc.run("cold")
    assert run["status"] == "done", run
    aug = (ledger.journal_dir / "imports/cold/2026-08.journal").read_text()
    assert "Opening balance: Bitcoin Cold storage" in aug and "0.39998590 BTC" in aug  # 0.5 - 0.1 - fee
    assert ledger_balance(ledger, "assets:bitcoin:cold", "BTC") == Decimal("0.33991934")
    ledger.check()


def test_rescan_in_progress_fails_the_run_without_touching_state(app, svc, node):
    node.overrides["getwalletinfo"] = "bitcoin_getwalletinfo_scanning.json"
    run = svc.run("cold")
    assert run["status"] == "failed"
    assert "rescanning wallet tally-test (42% done)" in run["error"]
    assert svc.links("cold") == []


def test_two_wallets_are_independent_connectors(app, svc, node):
    svc.register("bitcoin", display_name="Hot", connector_id="hot", secret="t:t", config={**CONFIG, "name": "Hot"})
    svc.factories["hot"] = lambda: node.connector("hot", {**CONFIG, "name": "Hot"})
    add_accounts(app.state.ctx, ["assets:bitcoin:cold", "assets:bitcoin:hot"])
    for cid, acct in (("cold", "assets:bitcoin:cold"), ("hot", "assets:bitcoin:hot")):
        svc.run(cid)
        svc.set_link(cid, "wallet", ledger_account=acct)
        assert svc.run(cid)["txns_new"] == 9
    jd = app.state.ctx.ledger.journal_dir
    assert (jd / "imports/cold/2026-08.journal").exists() and (jd / "imports/hot/2026-08.journal").exists()
    assert "ext_id:hot:tx:" in (jd / "imports/hot/2026-08.journal").read_text()
    app.state.ctx.ledger.check()


def _visible_bank_words(html: str) -> list[str]:
    """'bank' anywhere a person can read it: text, tooltips, phone labels, placeholders. The icon sprite and
    scripts are not copy."""
    import re

    html = re.sub(r"<svg[^>]*>\s*<symbol.*?</svg>", "", html, flags=re.S)
    html = re.sub(r"<script.*?</script>", "", html, flags=re.S)
    return re.findall(r".{0,40}\bbank.{0,40}", html, flags=re.I)


def test_a_bitcoin_wallet_is_never_called_a_bank(app, svc):
    """#160: discovered, linked, refreshed and then deliberately off, no page calls the wallet a bank."""
    client = TestClient(app, headers={"Authorization": "Bearer t"})
    tools = app.state.ctx.tools
    first = svc.run("cold")  # discovery: the wallet waits to be linked
    pages = {
        "home (unlinked)": client.get("/b/default/").text,
        "feeds (unlinked)": client.get("/b/default/connectors").text,
        "discovery run": client.get(f"/b/default/sync/runs/{first['id']}/status").text,
    }
    add_accounts(app.state.ctx, ["assets:bitcoin:cold"])
    svc.set_link("cold", "wallet", ledger_account="assets:bitcoin:cold")
    svc.run("cold")
    run = svc.run("cold")
    inspected = json.loads(tools.inspect_transactions("", limit=50))
    imported = [t for t in inspected["transactions"] if t.get("ext_id")]
    memo_txn = next(t for t in imported if "memo" in t["journal_entry"])
    # Deleting an imported entry leaves the books off from the wallet until the next refresh.
    gone = next(t for t in imported if t["transaction_id"] != memo_txn["transaction_id"])
    result = OperationalTools(app.state.ctx).delete_transaction(gone["transaction_id"], inspected["revision"])
    assert not result.startswith("ERROR"), result
    (link,) = svc.links("cold")
    assert link["needs_reconciliation"]  # the mismatch the issue asks to render
    memo_txn = next(
        t
        for t in json.loads(tools.inspect_transactions("", limit=50))["transactions"]
        if t.get("ext_id") == memo_txn["ext_id"]
    )
    pages |= {
        "home": client.get("/b/default/").text,
        "feeds": client.get("/b/default/connectors").text,
        "balances": client.get("/b/default/balances").text,
        "account": client.get("/b/default/accounts/assets:bitcoin:cold").text,
        "transaction sheet": client.get(f"/b/default/txn/{memo_txn['transaction_id']}").text,
        "all runs": client.get("/b/default/sync").text,
        "run status": client.get(f"/b/default/sync/runs/{run['id']}/status").text,
    }
    assert "match the wallet" in pages["home"] and "The wallet and the books disagree" in pages["feeds"]
    pages["agent refresh"] = svc.refresh_by_account("assets:bitcoin:cold")
    assert "In the wallet" in pages["feeds"] and "the wallet" in pages["agent refresh"]
    assert "Memo" in pages["transaction sheet"]
    found = {name: words for name, text in pages.items() if (words := _visible_bank_words(text))}
    assert found == {}


@pytest.mark.parametrize(
    "confirmations, trusted, pending",
    [pytest.param(-1, 0, 0, id="conflicted"), pytest.param(0, 0, 1, id="unconfirmed, still in Core's total")],
)
def test_a_receive_losing_its_confirmations_books_no_valuation_adjustment(
    app, svc, node, tmp_path, confirmations, trusted, pending
):
    def serve(method, result):
        path = tmp_path / f"{method}.json"
        path.write_text(json.dumps({"jsonrpc": "2.0", "result": result, "error": None}))
        node.overrides[method] = str(path)

    def balance(btc, unconfirmed=0):
        serve("getbalances", {"mine": {"trusted": btc, "untrusted_pending": unconfirmed, "immature": 0}})

    mined = int(dt.datetime(2026, 8, 1, tzinfo=dt.UTC).timestamp())
    row = {
        "txid": "1" * 64,
        "category": "receive",
        "amount": 1,
        "confirmations": 6,
        "time": mined,
        "blocktime": mined,
        "vout": 0,
        "address": "synthetic",
        "walletconflicts": [],
    }
    balance(1)
    serve("listsinceblock", {"transactions": [row]})
    svc.run("cold")
    add_accounts(app.state.ctx, ["assets:bitcoin:cold", "income:unrealized"])
    svc.set_link("cold", "wallet", ledger_account="assets:bitcoin:cold", valuation_account="income:unrealized")
    svc.run("cold")
    assert ledger_balance(app.state.ctx.ledger, "assets:bitcoin:cold", "BTC") == 1

    balance(trusted, pending)
    serve("listsinceblock", {"transactions": [{**row, "confirmations": confirmations}]})
    run = svc.run("cold")
    (account,) = run["accounts"]["accounts"]
    assert ledger_balance(app.state.ctx.ledger, "assets:bitcoin:cold", "BTC") == 1 and account["valuations"] == 0
    assert account["reconciled"] is False
