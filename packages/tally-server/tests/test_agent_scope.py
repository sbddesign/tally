"""Exercise selected-book credentials at the HTTP/MCP boundary, including shared feeds."""

import asyncio
import datetime as dt
import json
import threading
from contextlib import contextmanager

import pytest
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session
from tally_agent.client import TallyClient
from tally_agent.mcp import build_server
from tally_connectors import Snapshot
from tally_server.agents import AgentService
from tally_server.auth import Principal


@pytest.fixture
def scoped(app):
    root = app.state.ctx
    book = root.books.create("Business")
    actor = Principal("operator", "Operator", "cookie-shared")
    connection, token = AgentService(root.db).create(actor, "Business helper", [book["id"]])
    client = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    return root, book["id"], actor, connection, token, client


def call(scoped, tool, **args):
    _, book, _, _, _, client = scoped
    response = client.post(f"/v1/books/{book}/tools/{tool}", json=args)
    assert response.status_code == 200, response.text
    return response.json()["result"]


def seed_run(root, book, *, status="partial", visible_status="done", visible_error=None):
    root.sync.register("simplefin", display_name="Synthetic bank", connector_id="bank", secret="unused")
    root.db.execute(
        "INSERT INTO sync_runs(id,connector_id,started_at,finished_at,status,txns_new,txns_skipped,error,warnings,dry_run) "
        "VALUES(1,'bank','2026-09-14T00:00:00Z','2026-09-14T00:00:01Z',?,52,5,?,?,0)",
        (status, "default: auth required for hidden account", json.dumps(["hidden balance $84,200.00"])),
    )
    root.db.execute(
        "INSERT INTO book_sync_runs(run_id,book_id,status,txns_new,txns_skipped,error,git_sha) "
        "VALUES(1,'default','failed',47,3,'auth required for hidden account','deadbeef')"
    )
    root.db.execute(
        "INSERT INTO book_sync_runs(run_id,book_id,status,txns_new,txns_skipped,error,git_sha) VALUES(1,?,?,5,2,?,'cafe')",
        (book, visible_status, visible_error),
    )


@pytest.mark.parametrize("status", ["partial", "done"])
def test_scoped_run_views_hide_warnings_legacy_errors_and_hidden_outcomes(scoped, status):
    root, book, *_ = scoped
    seed_run(root, book, status=status)
    polled = json.loads(call(scoped, "sync_run_status", run_id=1))
    listed = json.loads(call(scoped, "list_sync_runs"))[0]
    feed = next(f for f in json.loads(call(scoped, "list_feeds")) if f["id"] == "bank")
    for result in (polled, listed, feed["last_run"]):
        assert result["status"] == "done"
        assert result["warnings"] == [] and result["error"] is None
        assert result["needs_reauth"] is False and result["reauth"] is None
        assert result["txns_new"] == 5 and result["txns_skipped"] == 2 and result["git_sha"] == "cafe"
        assert [b["book_id"] for b in result["books"]] == [book]
        assert not any(secret in json.dumps(result) for secret in ("default", "hidden", "84,200", "deadbeef"))
    # Operator views keep diagnostics; only the scoped projection changes.
    assert root.sync.get_run(1)["warnings"]
    assert root.sync.get_run(1)["needs_reauth"]


@pytest.mark.parametrize("status", ["running", "failed"])
def test_visible_book_outcome_and_auth_error_are_preserved(scoped, status):
    root, book, *_ = scoped
    seed_run(
        root, book, visible_status=status, visible_error="auth required for business" if status == "failed" else None
    )
    run = json.loads(call(scoped, "sync_run_status", run_id=1))
    assert run["status"] == status
    assert run["needs_reauth"] == (status == "failed")
    if status == "failed":
        assert "business" in run["error"] and run["reauth"]["url"]


def test_hidden_only_runs_and_future_fields_are_not_exposed(scoped, monkeypatch):
    root, book, *_ = scoped
    seed_run(root, book)
    get_run = root.sync.get_run

    def extended(self, run_id):
        run = get_run(run_id)
        run["future_financial_summary"] = "hidden balance"
        run["books"][0]["future_summary"] = "hidden balance"
        return run

    monkeypatch.setattr(type(root.sync), "get_run", extended)
    assert "future" not in call(scoped, "sync_run_status", run_id=1)
    root.db.execute("DELETE FROM book_sync_runs WHERE book_id=?", (book,))
    assert call(scoped, "sync_run_status", run_id=1) == "ERROR: run not found"
    assert json.loads(call(scoped, "list_sync_runs")) == []


def test_scoped_agent_can_start_and_poll_during_connector_fetch(scoped):
    root, _, *_ = scoped
    entered, release = threading.Event(), threading.Event()
    worker = []

    class SlowConnector:
        def fetch(self, window=None, *, balances_only=False):
            worker.append(threading.current_thread())
            entered.set()
            assert release.wait(10)
            return Snapshot(connector_id="slow", fetched_at=dt.datetime.now(dt.UTC), errors=["unclassified warning"])

    root.sync.factories["slow"] = SlowConnector
    try:
        started = json.loads(call(scoped, "sync_feed", connector_id="slow"))
        assert entered.wait(5)
        run = json.loads(call(scoped, "sync_run_status", run_id=started["id"]))
        assert run["status"] == "running" and run["books"] == []
        assert run["warnings"] == [] and run["accounts"] == {"accounts": [], "unmapped": []}
        assert json.loads(call(scoped, "list_sync_runs"))[0]["id"] == started["id"]
    finally:
        release.set()
        for thread in worker:
            thread.join(10)
            assert not thread.is_alive()
    assert json.loads(call(scoped, "sync_run_status", run_id=started["id"]))["status"] == "done"


def test_sync_feed_immediate_result_uses_scoped_projection(scoped, monkeypatch):
    root, book, *_ = scoped
    seed_run(root, book)
    monkeypatch.setattr(type(root.sync), "run", lambda *args, **kwargs: root.sync.get_run(1))
    result = json.loads(call(scoped, "sync_feed", connector_id="bank"))
    assert result["status"] == "done" and result["warnings"] == []
    assert "hidden" not in json.dumps(result)


def test_shared_feed_guards_cover_manual_shortcuts_before_side_effects(scoped):
    root, book, *_ = scoped
    hidden = root.sync.add_manual_account(name="Household", ledger_account="assets:household")
    visible = root.for_book(book).sync.add_manual_account(name="Business", ledger_account="assets:business")
    before_links = root.sync.links("manual")
    before_files = {str(p): p.read_bytes() for p in root.settings.inbox_dir.rglob("*") if p.is_file()}
    before_journal = root.for_book(book).ledger.journal.read_bytes()
    for name, args in [
        ("sync_feed", {"connector_id": "manual"}),
        ("sync_feed", {"connector_id": "manual", "dry_run": True}),
        ("record_statement_balance", {"account": "assets:business", "date": "2026-09-14", "balance": "10"}),
        ("commit_statement_import", {"account": "assets:business", "file": "guess.csv"}),
        (
            "add_manual_account",
            {"name": "New", "account": "assets:new", "opening_balance": "10", "opening_date": "2026-09-14"},
        ),
        (
            "link_feed_account",
            {"connector_id": "manual", "external_id": hidden["external_id"], "account": "assets:business"},
        ),
    ]:
        result = call(scoped, name, **args)
        assert result.startswith("ERROR:") and "scope" in result, result
        assert "default" not in result
    assert root.sync.links("manual") == before_links
    assert root.db.query("SELECT * FROM sync_runs") == []
    assert {str(p): p.read_bytes() for p in root.settings.inbox_dir.rglob("*") if p.is_file()} == before_files
    assert root.for_book(book).ledger.journal.read_bytes() == before_journal
    result = call(scoped, "refresh_account", account="business")
    assert "ERROR:" in result and "scope" in result
    assert root.db.query("SELECT * FROM sync_runs") == []
    feed = next(f for f in json.loads(call(scoped, "list_feeds")) if f["id"] == "manual")
    assert [link["external_id"] for link in feed["linked_accounts"]] == [visible["external_id"]]
    assert feed["accounts"] == {"mapped": 1, "unmapped": 0, "ignored": 0}


def test_mcp_scope_overrides_new_books_and_revocation(scoped):
    root, book, actor, connection, token, http = scoped
    later = root.books.create("Later")

    def send(method, url, headers, body, params):
        response = http.request(method, url, headers=headers, json=body, params=params)
        return response.status_code, response.json()

    client = TallyClient("http://testserver", token, send, book=book)

    async def run():
        async with create_connected_server_and_client_session(build_server(client)) as session:
            books = json.loads((await session.call_tool("list_books")).content[0].text)
            assert [b["id"] for b in books] == [book]
            for excluded in ("default", later["id"], "missing"):
                result = await session.call_tool("add_account", {"book": excluded, "account": "expenses:denied"})
                assert result.isError
            assert not (await session.call_tool("add_account", {"account": "expenses:allowed"})).isError
            assert client.book == book
            assert "expenses:denied" not in root.ledger.account_names()
            AgentService(root.db).revoke(actor, connection["id"])
            assert (await session.call_tool("current_date")).isError
            assert (await session.call_tool("list_books")).isError

    asyncio.run(run())


def test_scope_rechecked_after_acquiring_refresh_lock(scoped, monkeypatch):
    root, book, *_ = scoped
    root.for_book(book).sync.add_manual_account(name="Business", ledger_account="assets:business")
    connection_lock = type(root.sync).connection_lock

    @contextmanager
    def changed_before_lock(service, connector_id):
        # Simulate another worker assigning an account before this worker gets the lock.
        root.db.execute("UPDATE account_links SET book_id='default' WHERE connector_id=?", (connector_id,))
        with connection_lock(service, connector_id):
            yield

    monkeypatch.setattr(type(root.sync), "connection_lock", changed_before_lock)
    assert "outside" in call(scoped, "sync_feed", connector_id="manual")
    assert root.db.query("SELECT * FROM sync_runs") == []


def test_manual_opening_refresh_within_scope_still_works(scoped):
    root, book, *_ = scoped
    result = json.loads(
        call(
            scoped,
            "add_manual_account",
            name="Business",
            account="assets:business",
            opening_balance="10",
            opening_date="2026-08-18",
        )
    )
    assert result["opening_run"] == "done"
    assert root.for_book(book).ledger.total("assets:business") == 10
    assert "assets:business" not in root.ledger.account_names()
    assert root.sync.allowed_book_ids is None
    assert "new transaction(s) imported" in call(scoped, "refresh_account", account="business")


def test_refresh_guard_includes_retained_destinations_before_rediscovery(scoped):
    root, book, *_ = scoped
    root.for_book(book).sync.add_manual_account(name="Business", ledger_account="assets:business")
    root.db.execute(
        "INSERT INTO account_destinations(connector_id,external_id,book_id,ledger_account) "
        "VALUES('manual','removed-household','default','assets:household')"
    )
    assert "scope" in call(scoped, "sync_feed", connector_id="manual")
    assert "scope" in call(scoped, "refresh_account", account="business")
    assert root.db.query("SELECT * FROM sync_runs") == []
