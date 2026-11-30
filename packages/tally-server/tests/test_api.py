from tally_core.tools import AccountingTools
from tally_server.operational_tools import OperationalTools


def test_auth_required(anon, client):
    assert anon.get("/v1/today").status_code == 401
    assert anon.get("/v1/today").json()["error"]["code"] == "unauthorized"
    assert anon.get("/v1/today", headers={"Authorization": "Bearer nope"}).status_code == 401
    assert anon.get("/v1/today", cookies={"tally_token": "test-token"}).status_code == 200
    assert client.get("/v1/today").json() == {"today": "2026-08-18"}
    assert anon.get("/healthz").status_code == 200


def test_balances_and_periods(client):
    r = client.get(
        "/v1/balances", params={"query": "expenses", "period": "last month", "in_base": True, "depth": 2}
    ).json()
    assert r["resolved_period"] == "2026-07-01..2026-08-01"
    by = {row["account"]: row for row in r["rows"]}
    assert by["expenses:dining"]["amounts"][0]["quantity"] == 1941.6
    assert by["expenses:dining"]["text"] == "$1,941.60"


def test_balances_list_declared_accounts_that_hold_nothing(declared_client):
    by = {r["account"]: r for r in declared_client.get("/v1/balances", params={"query": "assets"}).json()["rows"]}
    # drained to zero: still listed, and still in its own commodity
    assert by["assets:fintech:strike:bitcoin"]["amounts"] == [
        {"quantity": 0.0, "commodity": "BTC", "text": "0.00000000 BTC"}
    ]
    assert by["assets:fintech:strike:bitcoin"]["text"] == "0.00000000 BTC"
    # declared but never posted to: listed as $0.00
    assert by["assets:savings:emergency"] == {"account": "assets:savings:emergency", "amounts": [], "text": "$0.00"}
    assert by["assets:fintech:strike:cash"]["text"] == "$0.00"
    # nonzero rows are as before, and the declared root is not a row of its own
    assert (
        by["assets:bank:checking"]["text"] == "$500.00"
        and by["assets:bitcoin:cold-storage"]["text"] == "0.01000000 BTC"
    )
    assert "assets" not in by

    # filters still apply on top; in_base keeps the zero row in dollars
    r = declared_client.get("/v1/balances", params={"query": "assets:fintech", "in_base": True}).json()
    assert [(x["account"], x["text"]) for x in r["rows"]] == [
        ("assets:fintech:strike:bitcoin", "$0.00"),
        ("assets:fintech:strike:cash", "$0.00"),
    ]
    r = declared_client.get("/v1/balances", params={"query": "assets", "depth": 2}).json()
    assert [x["account"] for x in r["rows"]] == ["assets:bank", "assets:bitcoin", "assets:fintech", "assets:savings"]

    # opting out restores the old list
    r = declared_client.get("/v1/balances", params={"query": "assets", "empty": False}).json()
    assert [x["account"] for x in r["rows"]] == ["assets:bank:checking", "assets:bitcoin:cold-storage"]


def test_transactions_and_prices(client):
    r = client.get("/v1/transactions", params={"query": "desc:Delta"}).json()
    assert r["total"] == 1 and r["transactions"][0]["postings"][0]["amount"] == "$486.00"
    assert client.get("/v1/prices/BTC").json() == {"commodity": "BTC", "price": 115000.0, "date": "2026-08-01"}
    assert client.get("/v1/prices/XYZ").json()["price"] is None


def test_post_transaction(client, settings):
    body = {
        "date": "2026-08-18",
        "description": "Coffee",
        "postings": [{"account": "expenses:coffee", "amount": "$4.00"}, {"account": "assets:bank:checking"}],
    }
    r = client.post("/v1/transactions", json=body)
    assert r.status_code == 201 and "Coffee" in r.json()["block"]
    assert "Coffee" in settings.main_journal.read_text()
    bad = client.post("/v1/transactions", json={**body, "date": "nope"})
    assert bad.status_code == 400 and bad.json()["error"]["code"] == "ledger_error"
    assert client.post("/v1/transactions", json={"date": "2026-08-18"}).status_code == 422


def test_tool_manifest_matches_core(client, app):
    names = [t["name"] for t in client.get("/v1/tools").json()["tools"]]
    assert names == [
        fn.__name__ for fn in app.state.ctx.tools.all_tools() + OperationalTools(app.state.ctx).all_tools()
    ]
    assert "refresh_account" in names and "net_worth" in names
    spend = next(t for t in client.get("/v1/tools").json()["tools"] if t["name"] == "spending_by_category")
    assert spend["params"][0] == {"name": "period", "type": "string", "required": False, "default": "last month"}
    assert spend["description"].startswith("Total spending per expense category")
    by = {t["name"]: {p["name"]: p for p in t["params"]} for t in client.get("/v1/tools").json()["tools"]}
    assert by["search_transactions"]["limit"] == {"name": "limit", "type": "integer", "required": False, "default": 20}
    assert by["add_transaction"]["amount"]["type"] == "number" and by["add_transaction"]["amount"]["required"] is True
    assert by["recent_transactions"]["count"]["type"] == "integer"


def test_tool_calls_match_direct_calls(client, app):
    direct: AccountingTools = app.state.ctx.tools
    assert client.post("/v1/tools/net_worth", json={}).json()["result"] == direct.net_worth()
    r = client.post("/v1/tools/spending_by_category", json={"period": "last month"}).json()["result"]
    assert "TOTAL SPENDING: $4,235.21" in r
    r = client.post(
        "/v1/tools/search_transactions", json={"query": "Kroger", "period": "this year", "limit": "3"}
    ).json()["result"]
    assert "showing 3" in r
    r = client.post(
        "/v1/tools/add_transaction",
        json={
            "date": "2026-08-18",
            "description": "x",
            "amount": "0.01 BTC",
            "from_account": "assets:bitcoin:cold-storage",
            "to_account": "assets:bitcoin:hot",
        },
    ).json()["result"]
    assert "Recorded" in r and "0.01000000 BTC" in r
    assert client.post("/v1/tools/nope", json={}).status_code == 404
    assert client.post("/v1/tools/account_balance", json={}).status_code == 422
    assert client.post("/v1/tools/account_balance", json={"bogus": 1}).status_code == 422
    # tool-level errors stay inside the string
    assert (
        client.post(
            "/v1/tools/add_transaction",
            json={"date": "bad", "description": "x", "amount": 1, "from_account": "a", "to_account": "b"},
        )
        .json()["result"]
        .startswith("ERROR")
    )
    assert client.post("/v1/tools/refresh_account", json={"account": "checking"}).json()["result"].startswith("ERROR")


def test_scheduler_starts_and_stops_with_the_app(settings):
    import datetime as dt

    from fastapi.testclient import TestClient
    from tally_server.app import create_app

    settings.scheduler = "daily@06:30"
    app = create_app(settings)
    sched = app.state.scheduler
    assert sched is not None and not sched.running
    assert sched.get_job("daily-sync") is not None
    assert sched.get_job("daily-price") is not None
    with TestClient(app) as c:  # entering the context runs the lifespan startup
        assert sched.running
        assert c.get("/healthz").status_code == 200
        nxt = sched.get_job("daily-sync").next_run_time
        assert nxt is not None and nxt.tzinfo is not None and nxt > dt.datetime.now(dt.UTC)
    assert not sched.running

    settings.scheduler = "bogus"
    assert getattr(create_app(settings).state, "scheduler", None) is None  # unparseable spec -> disabled, not fatal
