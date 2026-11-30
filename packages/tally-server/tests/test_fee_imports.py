"""Real hledger imports through filedrop, authenticated tools and MCP, including replay safety."""

import asyncio
import shutil
from decimal import Decimal
from pathlib import Path

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from tally_agent.client import TallyClient
from tally_agent.mcp import build_server
from tally_server.accounts import add_accounts
from tally_server.agents import AgentService
from tally_server.auth import Principal
from tally_server.sync.journal_delta import ledger_balance

FIXTURE = Path(__file__).resolve().parents[2] / "tally-connectors/tests/fixtures/filedrop_phoenix"
WALLET = "assets:phoenix"
FEES = ["expenses:fees:lightning", "expenses:fees:mining"]


@pytest.fixture
def phoenix(app):
    c = app.state.ctx.for_book(app.state.ctx.books.create("Phoenix")["id"])
    add_accounts(c, [WALLET, *FEES])
    svc = c.sync
    svc.register("filedrop", display_name="Phoenix files", connector_id="phoenix", secret=None)
    folder = Path(svc.config("phoenix")["dir"]) / "wallet"
    shutil.copytree(FIXTURE, folder)
    assert svc.run("phoenix")["status"] == "done"
    svc.set_link("phoenix", "wallet", ledger_account=WALLET, book_id=c.book_id)
    return c, svc, folder


def test_phoenix_import_reconciles_exact_fees_and_replays_once(phoenix):
    c, svc, folder = phoenix
    run = svc.run("phoenix")
    assert run["status"] == "done" and run["txns_new"] == 4, run
    assert run["accounts"]["accounts"][0]["reconciled"] is True
    assert ledger_balance(c.ledger, WALLET, "BTC") == Decimal("-0.00003012001")
    assert ledger_balance(c.ledger, FEES[0], "BTC") == Decimal("0.00000012001")
    assert ledger_balance(c.ledger, FEES[1], "BTC") == Decimal("0.00000001")
    c.ledger.check()
    tip = next(t for t in c.ledger.transactions() if t.tags.get("ext_id") == "phoenix:wallet:tip-1")
    assert len(tip.postings) == 4
    assert tip.postings[0].amounts[0].quantity == -0.00001008
    assert tip.postings[1].amounts[0].quantity == 0.00001
    assert tip.postings[2].amounts[0].quantity == 0.00000008
    before = (c.writer.directory / "imports/phoenix/2026-08.journal").read_bytes()
    shutil.copyfile(folder / "phoenix.csv", folder / "copy.csv")
    for rebuild in (False, True):
        if rebuild:
            svc.rebuild_index()
        repeat = svc.run("phoenix")
        assert repeat["status"] == "done" and repeat["txns_new"] == 0 and repeat["txns_skipped"] == 4, repeat
        assert (c.writer.directory / "imports/phoenix/2026-08.journal").read_bytes() == before


def test_undeclared_fee_leg_rolls_back_whole_import(phoenix):
    c, svc, folder = phoenix
    rules = folder / "csv.rules"
    rules.write_text(rules.read_text().replace(FEES[0], "expenses:fees:typo"))
    before = {p: p.read_bytes() for p in c.writer.directory.rglob("*.journal")}
    assert svc.run("phoenix")["status"] == "failed"
    assert {p: p.read_bytes() for p in c.writer.directory.rglob("*.journal")} == before
    assert svc.db.query("SELECT * FROM imported_txns WHERE connector_id='phoenix'") == []


def test_btc_csv_rounding_is_rejected_before_any_journal_write(phoenix):
    c, svc, folder = phoenix
    (folder / "phoenix.csv").write_text("date,net_btc,fee_btc,id\n2026-08-01,-0.00001008001,0.00000000001,tip-1\n")
    (folder / "csv.rules").write_text(
        "skip 1\nfields date, net_btc, fee_btc, id\ndecimal-mark .\n"
        "account1 assets:filedrop\namount1 %net_btc BTC\naccount2 equity:unclassified\n"
        "account3 expenses:fees:lightning\namount3 %fee_btc BTC\ncode %id\n"
    )
    (folder / "balances.csv").write_text("date,balance,currency\n2026-08-01,-0.00001008001,BTC\n")
    before = {p: p.read_bytes() for p in c.writer.directory.rglob("*.journal")}
    run = svc.run("phoenix")
    assert run["status"] == "failed", run
    assert "sat or msat" in str(run)
    assert {p: p.read_bytes() for p in c.writer.directory.rglob("*.journal")} == before
    assert svc.db.query("SELECT * FROM imported_txns WHERE connector_id='phoenix'") == []


def test_agent_import_during_sync_planning_cannot_duplicate(phoenix, monkeypatch):
    c, svc, _ = phoenix
    apply = type(svc)._apply

    def import_first(service, *pos, **kw):
        monkeypatch.setattr(type(svc), "_apply", apply)
        assert c.tools.import_transaction(**args()).startswith("Recorded:")
        return apply(service, *pos, **kw)

    monkeypatch.setattr(type(svc), "_apply", import_first)
    assert svc.run("phoenix")["status"] == "failed"
    assert len(c.ledger.transactions()) == 1
    retry = svc.run("phoenix")
    assert retry["status"] == "done" and retry["txns_new"] == 3 and retry["txns_skipped"] == 1, retry
    assert ledger_balance(c.ledger, WALLET, "BTC") == Decimal("-0.00003012001")


def test_missing_or_conflicting_wallet_currency_fails_without_writes(phoenix):
    c, svc, folder = phoenix
    (folder / "account.json").write_text('{"currency": "USD"}')
    assert svc.run("phoenix")["status"] == "failed"
    assert c.ledger.transactions() == []


def test_large_bitcoin_balance_keeps_millisatoshi_for_reconciliation(phoenix):
    c, _, _ = phoenix
    legs = [
        {"account": WALLET, "amount": "1000000.00000000001", "currency": "BTC"},
        {"account": "equity:unclassified", "currency": "BTC"},
    ]
    assert c.tools.import_transaction("2026-08-01", "Balance", legs, "precision:1").startswith("Recorded:")
    assert ledger_balance(c.ledger, WALLET, "BTC") == Decimal("1000000.00000000001")


def args():
    return {
        "date": "2026-08-01",
        "description": "Tip",
        "ext_id": "phoenix:wallet:tip-1",
        "postings": [
            {"account": WALLET, "amount": "-1008000", "currency": "msat"},
            {"account": FEES[0], "amount": "8000", "currency": "msat"},
            {"account": "equity:unclassified", "currency": "BTC"},
        ],
    }


def test_agent_tool_then_filedrop_share_journal_ids(phoenix, client):
    c, svc, _ = phoenix
    url = f"/v1/books/{c.book_id}/tools/import_transaction"
    assert client.post(url, json=args()).json()["result"].startswith("Recorded:")
    assert client.post(url, json=args()).json()["result"].startswith("Already imported:")
    run = svc.run("phoenix")
    assert run["status"] == "done" and run["txns_new"] == 3 and run["txns_skipped"] == 1, run
    assert ledger_balance(c.ledger, WALLET, "BTC") == Decimal("-0.00003012001")
    assert client.post(url, json=args()).json()["result"].startswith("Already imported:")


def test_mcp_exposes_array_and_agent_credentials_import_once(phoenix, app, client):
    c, _, _ = phoenix
    _, token = AgentService(app.state.ctx.db).create(Principal("operator", "Operator", "cookie-shared"), "Importer")

    def send(method, url, headers, body, params):
        response = client.request(method, url, headers=headers, json=body, params=params)
        return response.status_code, response.json()

    async def run():
        remote = TallyClient("http://testserver", token, send, book=c.book_id)
        async with create_connected_server_and_client_session(build_server(remote)) as session:
            spec = next(t for t in (await session.list_tools()).tools if t.name == "import_transaction")
            assert spec.inputSchema["properties"]["postings"]["type"] == "array"
            assert spec.inputSchema["properties"]["postings"]["items"]["type"] == "object"
            first = await session.call_tool("import_transaction", args())
            assert not first.isError and first.content[0].text.startswith("Recorded:")
            second = await session.call_tool("import_transaction", args())
            assert not second.isError and second.content[0].text.startswith("Already imported:")
            bad = args()
            bad["postings"][0]["account"] += "\n    expenses:fees  $1"
            assert (await session.call_tool("import_transaction", bad)).isError

    asyncio.run(run())
    assert len(c.ledger.transactions()) == 1
