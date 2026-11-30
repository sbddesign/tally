import threading

from tally_agent.client import TallyClient, TallyError, TallyUnreachable


def test_today_and_health(client):
    assert client.today() == "2026-08-18"
    assert client.health()["ok"] is True
    assert client.ping() is True


def test_manifest_has_all_tools(client):
    manifest = client.tools_manifest()
    names = [t["name"] for t in manifest]
    assert len(names) == len(set(names))
    assert {"add_account", "import_transaction", "categorize_transaction", "rename_account", "list_feeds"} <= set(names)
    assert names[0] == "list_accounts" and "refresh_account" in names and "current_date" in names
    spend = next(t for t in manifest if t["name"] == "spending_by_category")
    assert [p["name"] for p in spend["params"]] == ["period", "category"]


def test_call_tool_returns_tool_text(client):
    out = client.call_tool("net_worth")
    assert "NET WORTH" in out and "174,581.60" in out
    out = client.call_tool("spending_by_category", period="last month")
    assert "TOTAL SPENDING: $4,235.21" in out
    assert client.call_tool("refresh_account", account="checking").startswith("Synced checking: 0 new transactions")


def test_errors_are_strings_not_exceptions(client, testclient, make_sender):
    assert client.call_tool("no_such_tool").startswith("ERROR: not_found:")
    assert client.call_tool("account_balance", bogus=1).startswith("ERROR: validation:")
    anon = TallyClient("http://tally.test", "wrong", send=make_sender(testclient, token="wrong"))
    assert anon.call_tool("net_worth").startswith("ERROR: unauthorized:")
    try:
        anon.today()
    except TallyError as e:
        assert e.code == "unauthorized" and e.status == 401
    else:  # pragma: no cover
        raise AssertionError("expected TallyError")


def test_unreachable_server_is_an_error_string():
    c = TallyClient("http://127.0.0.1:9", "x")  # port 9 (discard): connection refused
    out = c.call_tool("net_worth")
    assert out.startswith("ERROR: cannot reach the tally server at http://127.0.0.1:9:")
    assert c.ping() is False
    try:
        c.today()
    except TallyUnreachable as e:
        assert str(e).startswith("cannot reach the tally server at http://127.0.0.1:9")
    else:  # pragma: no cover
        raise AssertionError("expected TallyUnreachable")


def test_use_is_thread_local(testclient, make_sender):
    calls: list[str] = []

    def fake(method, url, headers, json, params):
        calls.append(threading.current_thread().name)
        return 200, {"today": "1999-01-01"}

    c = TallyClient("http://tally.test", "eval", send=make_sender(testclient))
    c.use(fake)
    assert c.today() == "1999-01-01"
    seen: dict[str, str] = {}

    def other():
        seen["today"] = c.today()  # no override on this thread -> real in-process app

    t = threading.Thread(target=other, name="other")
    t.start()
    t.join()
    assert seen["today"] == "2026-08-18"
    assert calls == ["MainThread"]
    c.clear()
    assert c.today() == "2026-08-18"
