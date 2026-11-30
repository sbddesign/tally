import io
import json
import threading
from types import SimpleNamespace

import pytest
from tally_agent.approval import DENIED, DeletionGate, DeletionRequest, terminal_approval
from tally_agent.client import TallyClient, TallyError
from tally_agent.server import BookSession
from tally_agent.tools import build_tools

ACCOUNT = {"account": "assets:never-used", "confirm_account": "assets:never-used"}
TRANSACTION = {"transaction_id": 7, "expected_revision": "revision-one"}
ENTRY = "2026-08-01 Synthetic\n    assets:cash  $1\n    income:salary  $-1\n"


def make_client():
    calls = []

    def send(method, url, headers, json, params):
        calls.append((url, json))
        if url.endswith("inspect_transactions"):
            return 200, {
                "result": __import__("json").dumps(
                    {"revision": "revision-one", "transactions": [{"transaction_id": 7, "journal_entry": ENTRY}]}
                )
            }
        return 200, {"result": "deleted"}

    return TallyClient("http://tally.test", send=send, book="default"), calls


@pytest.mark.parametrize("name,args", [("delete_account", ACCOUNT), ("delete_transaction", TRANSACTION)])
def test_no_callback_and_decline_never_send_deletion(name, args):
    for approve in (None, lambda request: False, lambda request: "yes"):
        client, calls = make_client()
        gate = DeletionGate(approve)
        gate.call(client, "inspect_transactions", {})
        before = len(calls)
        assert gate.call(client, name, args) == DENIED
        assert len(calls) == before


def test_preview_is_from_inspection_and_arguments_are_frozen():
    client, calls = make_client()
    args = dict(TRANSACTION)
    seen = []

    def approve(request):
        seen.append(request)
        args["transaction_id"] = 99
        return True

    gate = DeletionGate(approve)
    assert "inspect_transactions again" in gate.call(client, "delete_transaction", args)
    assert calls == [] and seen == []
    gate.call(client, "inspect_transactions", {})
    assert gate.call(client, "delete_transaction", args) == "deleted"
    assert ENTRY in seen[0].summary
    assert json.loads(seen[0].arguments_json) == TRANSACTION
    assert calls[-1][1] == TRANSACTION
    assert seen[0].book_id == "default"
    assert "inspect_transactions again" in gate.call(client, "delete_transaction", args)
    assert len(seen) == 1


def test_book_switch_and_exception_deny():
    client, calls = make_client()

    def switch(request):
        client.book = "work"
        return True

    assert DeletionGate(switch).call(client, "delete_account", ACCOUNT) == DENIED
    assert not calls

    def interrupted(request):
        raise KeyboardInterrupt

    assert DeletionGate(interrupted).call(client, "delete_account", ACCOUNT) == DENIED
    client.book = None
    assert DeletionGate(lambda request: True).call(client, "delete_account", ACCOUNT) == DENIED
    assert not calls


def test_each_call_requires_fresh_approval_and_no_cross_book_snapshot():
    client, calls = make_client()
    decisions = iter([True, False])
    gate = DeletionGate(lambda request: next(decisions))
    assert gate.call(client, "delete_account", ACCOUNT) == "deleted"
    assert gate.call(client, "delete_account", ACCOUNT) == DENIED
    assert len(calls) == 1
    gate.call(client, "inspect_transactions", {})
    client.book = "work"
    assert "inspect_transactions again" in gate.call(client, "delete_transaction", TRANSACTION)


@pytest.mark.parametrize("answer,expected", [("y", True), ("Y", True), ("", False), ("yes", False), ("n", False)])
def test_terminal_default_deny(monkeypatch, answer, expected):
    import sys

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda: answer)
    assert terminal_approval(DeletionRequest("default", "delete_account", "{}", "Book: default")) is expected


@pytest.mark.parametrize("error", [EOFError, KeyboardInterrupt])
def test_terminal_close_denies(monkeypatch, error):
    import sys

    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)

    def closed():
        raise error

    monkeypatch.setattr("builtins.input", closed)
    assert not terminal_approval(DeletionRequest("default", "delete_account", "{}", "preview"))


def test_piped_yes_is_not_approval(monkeypatch):
    import sys

    monkeypatch.setattr(sys, "stdin", io.StringIO("y\n"))
    assert not terminal_approval(DeletionRequest("default", "delete_account", "{}", "preview"))
    assert sys.stdin.read() == "y\n"


def session_fixture(monkeypatch):
    import tally_agent.server as server

    events = []
    requested = threading.Event()

    def emit(**event):
        events.append(event)
        if event["type"] == "approval_request":
            requested.set()

    monkeypatch.setattr(server, "emit", emit)
    client, calls = make_client()
    session = BookSession(client, SimpleNamespace())
    session.state = {"id": 8, "book_id": "default"}
    session.busy = True
    return session, client, calls, events, requested


@pytest.mark.parametrize("approved", [True, False])
def test_protocol_one_shot_binding(monkeypatch, approved):
    session, client, calls, events, requested = session_fixture(monkeypatch)
    gate = DeletionGate(session.approve)
    result = []
    worker = threading.Thread(target=lambda: result.append(gate.call(client, "delete_account", ACCOUNT)))
    worker.start()
    try:
        assert requested.wait(3)
        event = events[-1]
        assert event["args"] == ACCOUNT and "pending manual uploads" in event["summary"]
        response = {**event, "type": "approval_response", "approved": approved}
        for invalid in (
            {"request_id": "forged"},
            {"book_id": "work"},
            {"id": 9},
            {"id": "8"},
            {"approved": "true"},
        ):
            assert not session.respond_to_approval({**response, **invalid})
        with pytest.raises(TallyError, match="Wait for the active"):
            session.select("work")
        with pytest.raises(TallyError, match="Wait for the active"):
            session.reset()
        assert not calls
        assert session.respond_to_approval(response)
        assert not session.respond_to_approval(response)
        worker.join(3)
        assert not worker.is_alive()
        assert result == ["deleted" if approved else DENIED]
        assert len(calls) == int(approved)
        assert events[-1]["type"] == "approval_closed"
        assert not session.respond_to_approval(response)
    finally:
        session.shutdown()
        worker.join(3)


@pytest.mark.parametrize("shutdown", [True, False])
def test_shutdown_or_timeout_denies_pending_and_late_responses(monkeypatch, shutdown):
    session, client, calls, events, requested = session_fixture(monkeypatch)
    session.approval_timeout = 0.05 if not shutdown else 120
    result = []
    worker = threading.Thread(
        target=lambda: result.append(DeletionGate(session.approve).call(client, "delete_account", ACCOUNT))
    )
    worker.start()
    assert requested.wait(3)
    event = events[-1]
    if shutdown:
        session.shutdown()
    worker.join(3)
    assert not worker.is_alive() and result == [DENIED] and not calls
    assert not session.respond_to_approval({**event, "approved": True})


def test_real_server_revision_change_while_user_reviews(client, app):
    client.book = "default"

    def approve(request):
        assert "Transaction:" in request.summary
        app.state.ctx.writer.append_transaction(
            "2026-08-18",
            "Concurrent synthetic write",
            [("assets:bank:checking", "$-1"), ("expenses:misc", "$1")],
        )
        return True

    tools = {t.name: t for t in build_tools(client, approve=approve)}
    inspected = json.loads(tools["inspect_transactions"](query="Kroger"))
    before = len(app.state.ctx.ledger.transactions())
    result = tools["delete_transaction"](
        transaction_id=inspected["transactions"][0]["transaction_id"],
        expected_revision=inspected["revision"],
    )
    assert "book changed" in result
    assert len(app.state.ctx.ledger.transactions()) == before + 1


@pytest.mark.parametrize("command", ["chat", "ask"])
@pytest.mark.parametrize("answer", ["y", "n", ""])
def test_cli_entrypoints_run_real_gate(monkeypatch, client, app, command, answer):
    import sys

    import dspy
    import tally_agent.agent as agent_module
    import tally_agent.cli as cli

    app.state.ctx.writer.declare_accounts(["assets:never-used"])

    class ScriptedAgent:
        def __init__(self, tools, **kwargs):
            self.tools = {tool.name: tool for tool in tools}

        def __call__(self, **kwargs):
            return dspy.Prediction(answer=self.tools["delete_account"](**ACCOUNT))

    inputs = iter((["delete account"] if command == "chat" else []) + [answer, "/quit"])
    monkeypatch.setattr("builtins.input", lambda *args: next(inputs))
    monkeypatch.setattr(sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr(sys.stderr, "isatty", lambda: True)
    monkeypatch.setattr(agent_module, "AccountingAgent", ScriptedAgent)
    monkeypatch.setattr(agent_module, "configure_lm", lambda *args: None)
    monkeypatch.setattr(agent_module, "load_optimized_prompt", lambda *args: False)
    monkeypatch.setattr(cli, "_client", lambda *args: client)
    assert cli.main([command] + (["delete account"] if command == "ask" else [])) == 0
    assert ("assets:never-used" in app.state.ctx.ledger.account_names()) is (answer != "y")


@pytest.mark.parametrize("decision", ["approve", "decline", "quit", "eof"])
def test_serve_stdin_pipeline_runs_gate_and_closes_pending(monkeypatch, client, app, decision):
    import sys

    import dspy
    import tally_agent.server as server

    app.state.ctx.writer.declare_accounts(["assets:never-used"])
    requested, finished = threading.Event(), threading.Event()
    events = []

    class ScriptedAgent:
        def __init__(self, tools):
            self.tools = {tool.name: tool for tool in tools}

        def __call__(self, **kwargs):
            return dspy.Prediction(answer=self.tools["delete_account"](**ACCOUNT))

    def emit(**event):
        events.append(event)
        if event["type"] == "approval_request":
            requested.set()
        if event["type"] in {"answer", "error"}:
            finished.set()

    def messages():
        yield json.dumps({"type": "ask", "id": 1, "book_id": "default", "text": "delete account"})
        assert requested.wait(5)
        request = next(e for e in events if e["type"] == "approval_request")
        if decision == "eof":
            return
        if decision in {"approve", "decline"}:
            yield json.dumps({**request, "type": "approval_response", "approved": decision == "approve"})
            assert finished.wait(5)
        yield '{"type":"quit"}'

    monkeypatch.setattr(sys, "stdin", messages())
    monkeypatch.setattr(server, "emit", emit)
    monkeypatch.setattr(server, "AccountingAgent", ScriptedAgent)
    monkeypatch.setattr(server, "configure_lm", lambda *args: None)
    monkeypatch.setattr(server, "load_optimized_prompt", lambda *args: False)
    monkeypatch.setattr(
        server,
        "TallyClient",
        lambda url, token, **kw: TallyClient(
            url,
            token,
            send=kw.get("send", client.send),
            book=kw.get("book"),
        ),
    )
    assert server.serve(SimpleNamespace(url=client.base_url, token=client.token, book="default")) == 0
    assert events[-1]["type"] == "bye"
    assert any(event["type"] == "approval_closed" for event in events)
    assert ("assets:never-used" in app.state.ctx.ledger.account_names()) is (decision != "approve")
