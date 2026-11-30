import html
import json
import re

import pytest
from fastapi.testclient import TestClient
from tally_server.agents import AgentService
from tally_server.auth import Principal


def browser(app, name=None):
    client = TestClient(app)
    if name is None:
        client.cookies.set("tally_token", app.state.ctx.settings.token)
        return client, Principal("operator", "Operator", "cookie-shared")
    users = app.state.ctx.users
    invite, _ = users.create_invite(name)
    user = users.accept_invite(invite)
    client.cookies.set("tally_session", users.create_session(user["id"]))
    return client, Principal("user", name, "session", user["id"])


def test_create_connect_revoke_never_shares_operator_key(app):
    human, actor = browser(app)
    response = human.post("/b/default/settings/agents", data={"name": "My helper"})
    assert response.status_code == 200 and response.headers["cache-control"] == "no-store"
    assert response.headers["referrer-policy"] == "same-origin"
    raw = re.search(r"tally_agent_[A-Za-z0-9_-]+", response.text)[0]
    assert app.state.ctx.settings.token not in response.text
    assert raw not in json.dumps(app.state.ctx.db.query("SELECT * FROM agent_connections"))
    assert raw not in human.get("/b/default/settings/agents").text
    agent = TestClient(app, headers={"Authorization": f"Bearer {raw}"})
    identity = agent.get("/v1/me").json()
    assert identity["kind"] == "agent" and identity["user_id"] is None and identity["agent_id"]
    assert agent.get("/v1/books").status_code == 200
    assert agent.get("/v1/books/default/tools").status_code == 200
    assert agent.post("/v1/books/default/tools/current_date", json={}).status_code == 200
    rows = AgentService(app.state.ctx.db).list(actor)
    assert rows[0]["last_used_at"]
    human.post(f"/b/default/settings/agents/{rows[0]['id']}/revoke")
    assert agent.post("/v1/books/default/tools/current_date", json={}).status_code == 401


def test_agent_connection_can_be_scoped_to_selected_books(app):
    other = app.state.ctx.books.create("Business")
    human, actor = browser(app)
    response = human.post(
        "/b/default/settings/agents",
        data={"name": "Book helper", "scope": "selected", "book_ids": other["id"]},
    )
    assert response.status_code == 200
    assert "Access: " + other["id"] in response.text
    config = json.loads(html.unescape(re.search(r'id="agent-config">(.*?)</pre>', response.text, re.S)[1]))
    assert config["mcpServers"]["tally"]["env"]["TALLY_BOOK"] == other["id"]
    assert f"/v1/books/{other['id']}/tools" in response.text
    raw = re.search(r"tally_agent_[A-Za-z0-9_-]+", response.text)[0]
    agent = TestClient(app, headers={"Authorization": f"Bearer {raw}"})

    visible_books = agent.get("/v1/books").json()["books"]
    assert [book["id"] for book in visible_books] == [other["id"]]
    assert agent.get(f"/v1/books/{other['id']}/tools").status_code == 200
    assert agent.post(f"/v1/books/{other['id']}/tools/current_date", json={}).status_code == 200
    assert agent.get("/v1/books/default/tools").status_code == 403
    assert agent.post("/v1/tools/current_date", json={}).status_code == 403
    created = agent.post(f"/v1/books/{other['id']}/tools/create_book", json={"name": "Hidden"}).json()["result"]
    assert created.startswith("ERROR:") and "restricted" in created
    assert len(app.state.ctx.books.list()) == 2
    assert AgentService(app.state.ctx.db).list(actor)[0]["book_scope"] == [other["id"]]


@pytest.mark.parametrize(
    "data",
    [
        {"scope": "selected"},
        {"scope": "selected", "book_ids": "missing"},
        {"scope": "selected", "book_ids": ["default", "missing"]},
        {"scope": "typo", "book_ids": "default"},
    ],
)
def test_invalid_or_stale_scope_does_not_create_a_connection(app, data):
    human, actor = browser(app)
    response = human.post("/b/default/settings/agents", data={"name": "Helper", **data})
    assert 'role="alert"' in response.text
    assert AgentService(app.state.ctx.db).list(actor) == []


def test_scoped_agent_sync_run_tools_hide_other_books(app):
    other = app.state.ctx.books.create("Business")
    _, actor = browser(app)
    _, raw = AgentService(app.state.ctx.db).create(actor, "Book helper", [other["id"]])
    app.state.ctx.db.execute(
        "INSERT INTO sync_runs(id,connector_id,started_at,finished_at,status,txns_new,txns_skipped,accounts_json,error,dry_run) "
        "VALUES(1,'bank','2026-09-14T00:00:00Z','2026-09-14T00:00:01Z','partial',52,5,?,? ,0)",
        (
            json.dumps(
                {
                    "accounts": [
                        {"book_id": "default", "external_id": "hidden"},
                        {"book_id": other["id"], "external_id": "visible"},
                    ],
                    "unmapped": [{"id": "hidden-unmapped"}],
                }
            ),
            "default: secret failure in the other book",
        ),
    )
    app.state.ctx.db.execute(
        "INSERT INTO book_sync_runs(run_id,book_id,status,txns_new,txns_skipped,error,git_sha) VALUES(1,'default','failed',47,3,'secret failure in the other book','deadbeef')"
    )
    app.state.ctx.db.execute(
        "INSERT INTO book_sync_runs(run_id,book_id,status,txns_new,txns_skipped,error,git_sha) VALUES(1,?,'done',5,2,NULL,'cafe')",
        (other["id"],),
    )
    agent = TestClient(app, headers={"Authorization": f"Bearer {raw}"})

    status = json.loads(
        agent.post(f"/v1/books/{other['id']}/tools/sync_run_status", json={"run_id": 1}).json()["result"]
    )
    assert [book["book_id"] for book in status["books"]] == [other["id"]]
    assert status["txns_new"] == 5 and status["txns_skipped"] == 2
    assert status["error"] is None and status["git_sha"] == "cafe"
    assert status["accounts"] == {"accounts": [{"book_id": other["id"], "external_id": "visible"}], "unmapped": []}
    assert "default" not in json.dumps(status)
    assert "secret failure" not in json.dumps(status)

    runs = json.loads(agent.post(f"/v1/books/{other['id']}/tools/list_sync_runs", json={}).json()["result"])
    assert len(runs) == 1
    assert [book["book_id"] for book in runs[0]["books"]] == [other["id"]]


@pytest.mark.parametrize(
    "method,path,data",
    [
        ("GET", "/settings/agents", None),
        ("POST", "/settings/agents", {"name": "Persistent helper"}),
        ("GET", "/v1/users", None),
        ("POST", "/v1/books", {"id": "hidden", "name": "Hidden"}),
        ("POST", "/webauthn/register/options", {}),
        ("POST", "/v1/connectors", {"kind": "strike", "values": {}}),
        ("DELETE", "/v1/connectors/manual", None),
        ("POST", "/settings/tokens", {"name": "Escape token"}),
    ],
)
def test_agent_cannot_escape_accounting_surface(app, method, path, data):
    _, actor = browser(app, "Member")
    _, token = AgentService(app.state.ctx.db).create(actor, "Helper")
    agent = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    response = agent.request(method, path, json=data, follow_redirects=False)
    assert response.status_code == 403, response.text


def test_members_only_manage_their_own_operator_manages_all_and_user_removal_revokes(app):
    owner, op = browser(app)
    alice_browser, alice = browser(app, "Alice")
    bob_browser, bob = browser(app, "Bob")
    service = AgentService(app.state.ctx.db)
    alice_agent, raw = service.create(alice, "Alice agent")
    bob_agent, _ = service.create(bob, "Bob agent")
    assert "Alice agent" not in bob_browser.get("/settings/agents").text
    response = bob_browser.post(f"/settings/agents/{alice_agent['id']}/revoke")
    assert "no such agent" in response.text and service.resolve(raw)
    assert len(service.list(op)) == 2
    owner.post(f"/settings/agents/{bob_agent['id']}/revoke")
    assert service.list(bob) == []
    app.state.ctx.users.remove_user(alice.user_id)
    assert service.resolve(raw) is None


def test_management_requires_human_browser_and_same_origin(app, client):
    assert client.post("/settings/agents", data={"name": "Bearer cannot mint"}).status_code == 403
    human, _ = browser(app)
    r = human.post("/settings/agents", data={"name": "Cross site"}, headers={"Origin": "https://attacker.test"})
    assert r.status_code == 401
    assert app.state.ctx.db.query("SELECT * FROM agent_connections") == []


@pytest.mark.parametrize(
    "tool,args",
    [
        ("account_balance", {"account": "--file=/host-secret"}),
        ("search_transactions", {"query": "anything --output=/host-file"}),
        ("spending_by_category", {"category": "expenses --file=/host-secret"}),
        (
            "add_transaction",
            {
                "date": "2026-09-06",
                "description": "Injected\ninclude /host-secret",
                "amount": 1,
                "from_account": "assets:cash",
                "to_account": "expenses:food",
            },
        ),
    ],
)
def test_accounting_tool_arguments_cannot_become_host_access(app, tool, args):
    _, actor = browser(app)
    _, raw = AgentService(app.state.ctx.db).create(actor, "Helper")
    agent = TestClient(app, headers={"Authorization": f"Bearer {raw}"})
    assert agent.post(f"/v1/books/default/tools/{tool}", json=args).status_code == 422


def test_mcp_install_command_stops_after_failed_download(app, tmp_path):
    import html
    import os
    import subprocess

    human, _ = browser(app)
    response = human.post("/b/default/settings/agents", data={"name": "Synthetic helper"})
    command = html.unescape(re.search(r'id="agent-install">(.*?)</pre>', response.text, re.S)[1])
    assert "/install.sh?mcp=1" in command
    assert "TALLY_API_TOKEN" not in command
    curl = tmp_path / "curl"
    curl.write_text('#!/bin/sh\nprintf "this must never execute" > "$4"\nexit 22\n')
    curl.chmod(0o755)
    result = subprocess.run(
        ["sh", "-c", command],
        env={**os.environ, "PATH": f"{tmp_path}:{os.environ['PATH']}"},
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 22
    assert "not found" not in result.stderr
