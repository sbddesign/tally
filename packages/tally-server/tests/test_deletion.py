import asyncio
import datetime as dt
import json
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from tally_agent.client import TallyClient
from tally_agent.mcp import build_server
from tally_core.models import LedgerError
from tally_core.writer import Append
from tally_server.agents import AgentService
from tally_server.auth import Principal
from tally_server.deletion import delete_account, delete_transaction
from tally_server.errors import ApiError


def inspect(c, query):
    result = json.loads(c.tools.inspect_transactions(query))
    return result["transactions"][0]["transaction_id"], result["revision"]


def journal(c):
    return {p: p.read_bytes() for p in c.ledger.journal_dir.rglob("*.journal")}


def test_delete_releases_import_id_and_allows_correct_reimport(declared_client):
    c = declared_client.app.state.ctx

    def add(amount):
        return c.tools.import_transaction(
            "2026-08-18",
            "Synthetic wrong import",
            [
                {"account": "assets:bank:checking", "amount": str(-amount), "currency": "USD"},
                {"account": "expenses:groceries", "amount": str(amount), "currency": "USD"},
            ],
            "fixture:repair",
        )

    assert not add(12).startswith("ERROR")
    c.sync.rebuild_index()
    other = c.books.create("Other")
    c.db.execute(
        "INSERT INTO imported_txns(book_id,connector_id,ext_txn_id,journal_file,run_id,imported_at) VALUES(?,?,?,?,?,?)",
        (other["id"], "fixture", "fixture:repair", "manual", None, "now"),
    )
    tid, revision = inspect(c, "Synthetic wrong import")
    assert delete_transaction(c.sync, tid, revision)["deleted_transaction_id"] == tid
    assert not c.db.one("SELECT 1 FROM imported_txns WHERE book_id='default' AND ext_txn_id='fixture:repair'")
    assert c.db.one("SELECT 1 FROM imported_txns WHERE book_id=?", (other["id"],))
    with pytest.raises(LedgerError, match="book changed"):
        delete_transaction(c.sync, tid, revision)
    assert not add(10).startswith("ERROR")
    assert len([t for t in c.ledger.transactions() if t.tags.get("ext_id") == "fixture:repair"]) == 1
    c.ledger.check()


def test_delete_import_updates_reconciliation_and_preserves_other_assertions(declared_client, monkeypatch):
    c = declared_client.app.state.ctx
    monkeypatch.setattr(c.sync, "_refresh_manual", lambda: c.sync.run("manual", wait=True))
    for name in ("Cash", "Other cash"):
        c.sync.add_manual_account(
            name=name,
            ledger_account="assets:" + name.lower().replace(" ", "-"),
            opening=Decimal("100"),
            opening_date=dt.date(2026, 8, 1),
        )
    c.sync.store_file(
        "manual",
        c.sync.manual_link("assets:cash")["external_id"],
        "test.csv",
        b"date,amount,description,id\n2026-08-02,20,Synthetic deposit,deposit\n",
    )
    c.sync.run("manual", wait=True)
    c.sync.record_balance(c.sync.manual_link("assets:cash")["external_id"], dt.date(2026, 8, 3), Decimal("120"))
    assert not c.sync.manual_link("assets:cash")["needs_reconciliation"]
    tid, revision = inspect(c, "Synthetic deposit")
    result = delete_transaction(c.sync, tid, revision)
    assert result["reconciliation"] == [
        {"account": "assets:cash", "delta": "20.00", "currency": "USD", "needs_reconciliation": True}
    ]
    assert c.sync.manual_link("assets:cash")["needs_reconciliation"]
    assertions = (c.ledger.journal_dir / "imports/manual/assertions.journal").read_text()
    assert "assets:cash" not in assertions and "assets:other-cash" in assertions
    c.ledger.check()
    # The file still holds the row, but it stays deleted, so the recorded balance stays unmet and flagged (#174).
    assert c.sync.run("manual", wait=True)["status"] == "done"
    assert not [t for t in c.ledger.transactions() if t.description == "Synthetic deposit"]
    assert c.sync.manual_link("assets:cash")["needs_reconciliation"]


def test_delete_preserves_dedupe_while_duplicate_remains(declared_client):
    c = declared_client.app.state.ctx
    block = (
        "2026-08-01 Duplicate  ; ext_id:fixture:duplicate\n    assets:bank:checking  $1\n    equity:unclassified\n\n"
    )
    c.writer.commit([Append("manual/duplicates.journal", block + block)])
    c.sync.rebuild_index()
    delete_transaction(c.sync, *inspect(c, "Duplicate"))
    assert c.db.one("SELECT 1 FROM imported_txns WHERE ext_txn_id='fixture:duplicate'")
    assert len([t for t in c.ledger.transactions() if t.description == "Duplicate"]) == 1


def test_delete_failed_assertion_and_database_failure_roll_back(declared_client, monkeypatch):
    c = declared_client.app.state.ctx
    c.writer.append_transaction("2026-08-18", "Protected assertion", [("assets:bank:checking", "$0 = $500")])
    before = journal(c)
    with pytest.raises(LedgerError):
        delete_transaction(c.sync, *inspect(c, "Paycheck"))
    assert journal(c) == before
    with pytest.raises(LedgerError, match="assertions"):
        delete_transaction(c.sync, *inspect(c, "Protected assertion"))
    c.tools.import_transaction(
        "2026-08-19",
        "Rollback",
        [
            {"account": "assets:bank:checking", "amount": "1", "currency": "USD"},
            {"account": "equity:unclassified", "amount": "-1", "currency": "USD"},
        ],
        "fixture:rollback",
    )
    before = journal(c)
    original = c.db.execute

    def fail(sql, params=()):
        if sql.startswith("DELETE FROM imported_txns"):
            raise RuntimeError("synthetic DB failure")
        return original(sql, params)

    monkeypatch.setattr(c.db, "execute", fail)
    with pytest.raises(RuntimeError, match="synthetic DB failure"):
        delete_transaction(c.sync, *inspect(c, "Rollback"))
    assert journal(c) == before


def test_delete_account_cleans_manual_uploads_and_name_can_be_reused(declared_client):
    c = declared_client.app.state.ctx
    other = c.books.create("Other")
    other_c = c.for_book(other["id"])
    other_c.sync.add_manual_account(name="Typo", ledger_account="assets:typo")
    link = c.sync.add_manual_account(name="Typo", ledger_account="assets:typo")
    slug = link["external_id"]
    c.sync.stage_upload(slug, "pending.csv", b"date,amount,description\n")
    folder = c.sync.inbox_dir("manual") / slug
    staged = c.sync.inbox_dir("manual") / ".staging" / slug
    with pytest.raises(ApiError, match="Confirm"):
        delete_account(c.sync, "assets:typo", "typo")
    delete_account(c.sync, "assets:typo", "assets:typo")
    assert not folder.exists() and not staged.exists()
    for table in ("account_links", "account_state", "staged_accounts", "staged_txns", "account_destinations"):
        assert not c.db.one(f"SELECT 1 FROM {table} WHERE connector_id='manual' AND external_id=?", (slug,))
    assert "assets:typo" not in c.ledger.account_names(declared_only=True)
    assert other_c.sync.manual_link("assets:typo")
    assert c.sync.add_manual_account(name="Typo", ledger_account="assets:typo")


@pytest.mark.parametrize(
    "account,reason",
    [
        ("assets:fintech:strike:bitcoin", "activity"),
        ("assets:fintech:strike", "child"),
        ("equity:unclassified", "Built-in"),
    ],
)
def test_delete_account_refuses_history_children_and_reserved(declared_client, account, reason):
    c = declared_client.app.state.ctx
    if account == "assets:fintech:strike":
        c.writer.declare_accounts([account])
    before = journal(c)
    with pytest.raises((ApiError, LedgerError), match=reason):
        delete_account(c.sync, account, account)
    assert journal(c) == before


def test_account_database_failure_restores_folders_and_declaration(declared_client, monkeypatch):
    c = declared_client.app.state.ctx
    link = c.sync.add_manual_account(name="Typo", ledger_account="assets:typo")
    folder = c.sync.inbox_dir("manual") / link["external_id"]
    before, metadata = journal(c), (folder / "account.json").read_bytes()
    original = c.db.execute

    def fail(sql, params=()):
        if sql.startswith("DELETE FROM staged_accounts"):
            raise RuntimeError("synthetic DB failure")
        return original(sql, params)

    monkeypatch.setattr(c.db, "execute", fail)
    with pytest.raises(RuntimeError, match="synthetic DB failure"):
        delete_account(c.sync, "assets:typo", "assets:typo")
    assert journal(c) == before and (folder / "account.json").read_bytes() == metadata
    assert c.sync.manual_link("assets:typo")


def test_account_delete_browser_confirmation_and_book_routing(declared_client):
    client = declared_client
    c = client.app.state.ctx
    client.cookies.set("tally_token", c.settings.token)
    path = "/b/default/accounts/assets:savings:emergency/delete"
    page = client.get(path)
    assert page.status_code == 200 and "There is no undo button" in page.text and 'class="btn btn-delete"' in page.text
    assert f'action="{path}"' in page.text
    assert client.post(path, data={}).status_code == 422
    r = client.post(path, data={"confirm_account": "assets:savings:emergency"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/b/default/balances"
    assert "assets:savings:emergency" not in c.ledger.account_names(declared_only=True)


def test_dedicated_agent_deletion_over_mcp_and_revocation(declared_client):
    c = declared_client.app.state.ctx
    owner = Principal("operator", "Operator", "cookie-shared")
    agents = AgentService(c.db)
    connection, token = agents.create(owner, "Repair")

    def send(method, url, headers, body, params):
        r = declared_client.request(method, url, headers=headers, json=body, params=params)
        return r.status_code, r.json()

    async def run():
        client = TallyClient("http://testserver", token, send, book="default")
        async with create_connected_server_and_client_session(build_server(client)) as session:
            assert {"delete_account", "delete_transaction"} <= {t.name for t in (await session.list_tools()).tools}
            result = await session.call_tool(
                "delete_account", {"account": "assets:savings:emergency", "confirm_account": "assets:savings:emergency"}
            )
            assert not result.isError, result
            tid, revision = inspect(c, "Groceries")
            result = await session.call_tool(
                "delete_transaction", {"transaction_id": tid, "expected_revision": revision}
            )
            assert not result.isError, result
            agents.revoke(owner, connection["id"])
            assert (
                await session.call_tool(
                    "delete_account",
                    {"account": "assets:fintech:strike:cash", "confirm_account": "assets:fintech:strike:cash"},
                )
            ).isError

    asyncio.run(run())


def test_deletion_conflict_and_cross_book_revision(declared_client):
    c = declared_client.app.state.ctx
    args = inspect(c, "Groceries")
    other = c.for_book(c.books.create("Other")["id"])
    with pytest.raises(LedgerError, match="book changed"):
        delete_transaction(other.sync, *args)
    c.sync._active["manual"] = 1
    with pytest.raises(ApiError, match="running"):
        delete_transaction(c.sync, *args)
    c.sync._active.clear()

    def remove(_):
        try:
            return delete_transaction(c.sync, *args)
        except LedgerError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(remove, range(2)))
    assert sum(isinstance(r, dict) for r in results) == 1
    assert any("book changed" in r for r in results if isinstance(r, str))


def test_pending_manual_operations_cannot_recreate_deleted_folder(declared_client):
    c = declared_client.app.state.ctx
    link = c.sync.add_manual_account(name="Delete me", ledger_account="assets:delete-me")
    slug = link["external_id"]
    token = c.sync.stage_upload(slug, "pending.csv", b"date,amount,description\n2026-08-18,10,Pending\n")
    folder = c.sync.inbox_dir("manual") / slug
    operations = [
        lambda: c.sync.store_file("manual", slug, "late.csv", b"late"),
        lambda: c.sync.stage_upload(slug, "late.csv", b"late"),
        lambda: c.sync.preview_import(slug, token, "skip 1\nfields date,amount,description\n"),
        lambda: c.sync.commit_import(slug, token),
        lambda: c.sync.record_balance(slug, dt.date(2026, 8, 18), Decimal("10")),
    ]
    # The separate file lock protects writes without excluding background refreshes.
    with c.sync.manual_files_lock():
        for operation in operations:
            with pytest.raises(ApiError, match="running"):
                operation()
    delete_account(c.sync, "assets:delete-me", "assets:delete-me")
    for operation in operations:
        with pytest.raises(ApiError, match="no manual account"):
            operation()
    assert not folder.exists()
    assert not (c.sync.inbox_dir("manual") / ".staging" / slug).exists()


def test_background_refresh_does_not_block_manual_file_work(declared_client):
    c = declared_client.app.state.ctx
    slug = c.sync.add_manual_account(name="Concurrent cash", ledger_account="assets:concurrent")["external_id"]
    csv = b"date,amount,description\n2026-08-18,10,Synthetic pending\n"
    with c.sync.connection_lock("manual"):
        c.sync._active["manual"] = 123
        try:
            token = c.sync.stage_upload(slug, "pending.csv", csv)
            c.sync.preview_import(slug, token, "skip 1\nfields date,amount,description\naccount1 assets:filedrop\n")
            assert c.sync.commit_import(slug, token) is None  # queued refresh; file write succeeds
            assert c.sync.record_balance(slug, dt.date(2026, 8, 18), Decimal("10")) is None
            assert c.sync.store_file("manual", slug, "second.csv", csv).exists()
            with pytest.raises(ApiError, match="running"):
                delete_account(c.sync, "assets:concurrent", "assets:concurrent")
        finally:
            c.sync._active.clear()
    assert c.sync.run("manual", wait=True)["status"] == "done"
