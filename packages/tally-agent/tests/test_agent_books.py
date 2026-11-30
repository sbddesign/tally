"""Book-bound HTTP tools and in-memory terminal conversation lifetimes."""

import threading
from types import SimpleNamespace

import pytest
from tally_agent.client import TallyClient, TallyError
from tally_agent.server import BookSession

BOOKS = [{"id": "default", "name": "Personal"}, {"id": "work", "name": "Business"}]


def sender(method, url, headers, json, params):
    if url.endswith("/v1/books"):
        return 200, {"books": BOOKS}
    if url.endswith("/tools"):
        return 200, {"tools": []}
    return 200, {"result": url}


def test_client_tools_are_bound_and_invalid_selection_does_not_change_book():
    client = TallyClient("http://tally.test", send=sender)
    with pytest.raises(TallyError, match="Select a book"):
        client.select_book()
    client.select_book("work")
    assert client.call_tool("net_worth") == "http://tally.test/v1/books/work/tools/net_worth"
    with pytest.raises(TallyError, match="Unknown book"):
        client.select_book("missing")
    assert client.book == "work"


def test_session_restores_conversations_and_rejects_busy_switch(monkeypatch):
    import tally_agent.server as server

    entered, finish = threading.Event(), threading.Event()
    events = []

    class Conversation:
        def __init__(self, client, cfg, agent=None):
            self.client, self.history = client, []

        def ask(self, text):
            entered.set()
            assert finish.wait(5)
            self.history.append(text)
            return SimpleNamespace(answer=self.client.book)

        def reset(self):
            self.history.clear()

    monkeypatch.setattr(server, "Conversation", Conversation)
    monkeypatch.setattr(server, "AccountingAgent", lambda _: object())
    monkeypatch.setattr(server, "load_optimized_prompt", lambda *args: False)
    monkeypatch.setattr(server, "emit", lambda **event: events.append(event))
    session = BookSession(
        TallyClient("http://tally.test", send=sender), SimpleNamespace(optimized_prompt_path=lambda: None)
    )
    with pytest.raises(TallyError, match="Select a book"):
        session.ask({"id": 1, "text": "hello"})
    session.select("default")
    worker = session.ask({"id": 2, "book_id": "default", "text": "personal question"})
    try:
        assert entered.wait(3)
        with pytest.raises(TallyError, match="Wait for the active"):
            session.select("work")
        with pytest.raises(TallyError, match="Wait for the active"):
            session.reset()
    finally:
        finish.set()
        worker.join(5)
    assert events[-1] == {"type": "answer", "id": 2, "book_id": "default", "text": "default"}
    session.select("work")
    session.ask({"id": 3, "book_id": "work", "text": "work question"}).join(5)
    session.reset()
    session.select("default")
    assert session.conversations["default"].history == ["personal question"]
    assert session.conversations["work"].history == []
    with pytest.raises(TallyError, match="does not match"):
        session.ask({"id": 4, "book_id": "work", "text": "stale question"})
