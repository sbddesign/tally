import asyncio
import json

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from tally_agent.client import TallyClient
from tally_agent.mcp import build_server
from tally_server.agents import AgentService
from tally_server.auth import Principal


@pytest.mark.parametrize("identity", ["operator_agent", "member_agent", "member", "operator"])
def test_tools_cannot_manage_credentials_even_for_operator_agents(declared_client, monkeypatch, identity):
    from tally_connectors.strike.connector import StrikeConnector

    root = declared_client.app.state.ctx
    actor = Principal("operator", "Operator", "cookie-shared")
    if identity.startswith("member"):
        invite, _ = root.users.create_invite("Member")
        member = root.users.accept_invite(invite)
        actor = Principal("user", "Member", "session", member["id"])
    if identity.endswith("agent"):
        _, token = AgentService(root.db).create(actor, "Helper")
    elif identity == "member":
        _, token = root.users.create_api_token(actor.user_id, "Member token")
    else:
        token = root.settings.token
    headers = {"Authorization": f"Bearer {token}"}
    monkeypatch.setattr(
        StrikeConnector, "prepare_setup", classmethod(lambda cls, values, **kwargs: (values["api_key"], {}))
    )
    monkeypatch.setattr(root.sync, "run", lambda *args, **kwargs: {"id": 123, "status": "queued"})
    # Seed a real credential through the human service to prove denied calls cannot rotate or remove it.
    root.sync.connect("strike", {"api_key": "synthetic-secret-original"}, connector_id="synthetic-strike")
    path = root.sync._secret_path("synthetic-strike")
    before = path.read_bytes()
    denied = {
        "connect_feed": {"kind": "strike", "values": {"api_key": "synthetic-secret-new"}},
        "update_feed_credential": {"connector_id": "synthetic-strike", "values": {"api_key": "synthetic-secret-new"}},
        "remove_feed": {"connector_id": "synthetic-strike"},
        "connect_bitcoin_wallet": {"settings": {"rpc_auth": "synthetic-secret-new"}},
        "bitcoin_setup_status": {"job_id": 1},
        "resume_bitcoin_setup": {"job_id": 1},
    }
    manifest = declared_client.get("/v1/books/default/tools", headers=headers).json()["tools"]
    assert not denied.keys() & {t["name"] for t in manifest}
    for name, args in denied.items():
        for prefix in ("/v1/tools", "/v1/books/default/tools"):
            response = declared_client.post(f"{prefix}/{name}", headers=headers, json=args)
            assert response.status_code == 404, response.text
            assert "synthetic-secret" not in response.text
    if identity.endswith("agent"):
        for method, route in (
            ("POST", "/v1/connectors"),
            ("PUT", "/v1/connectors/synthetic-strike/credential"),
            ("DELETE", "/v1/connectors/synthetic-strike"),
            ("POST", "/v1/bitcoin/setups"),
            ("POST", "/v1/bitcoin/setups/1/resume"),
            ("POST", "/v1/users/invites"),
            ("DELETE", "/v1/users/1"),
            ("POST", "/settings/agents"),
            ("POST", "/settings/tokens"),
        ):
            assert declared_client.request(method, route, headers=headers, json={}).status_code == 403
    assert path.read_bytes() == before
    assert {r["id"] for r in root.sync.list_connectors()} == {"manual", "synthetic-strike"}
    assert declared_client.post("/v1/books/default/tools/check_book", headers=headers, json={}).status_code == 200


def test_mcp_bookkeeping_manual_accounts_rename_and_revocation(declared_client):
    root = declared_client.app.state.ctx
    other = root.books.create("Separate")
    agents = AgentService(root.db)
    owner = Principal("operator", "Operator", "cookie-shared")
    connection, token = agents.create(owner, "Bookkeeper")

    def send(method, url, headers, body, params):
        r = declared_client.request(method, url, headers=headers, json=body, params=params)
        return r.status_code, r.json()

    client = TallyClient("http://testserver", token, send, book="default")

    async def run():
        async with create_connected_server_and_client_session(build_server(client)) as session:

            async def call(name, args=None):
                result = await session.call_tool(name, args or {})
                assert not result.isError, result.content
                return result.content[0].text

            manifest = {tool.name: tool for tool in (await session.list_tools()).tools}
            assert {
                "list_feeds",
                "categorize_transaction",
                "update_transaction",
                "link_feed_account",
            } <= manifest.keys()
            await call("add_account", {"account": "expenses:synthetic"})
            await call(
                "add_transaction",
                {
                    "date": "2026-08-18",
                    "description": "Synthetic categorize me",
                    "amount": 25,
                    "from_account": "assets:bank:checking",
                    "to_account": "equity:unclassified",
                },
            )
            inspected = json.loads(await call("inspect_transactions", {"query": "Synthetic categorize me"}))
            txn = inspected["transactions"][0]
            assert txn["ext_id"] is None and txn["ext_ids"] == []
            assert txn["raw_descriptor"] is None
            assert {p["account"] for p in txn["postings"]} == {"assets:bank:checking", "equity:unclassified"}
            assert all(isinstance(a["amount"], str) for p in txn["postings"] for a in p["amounts"])
            await call(
                "categorize_transaction",
                {
                    "transaction_id": txn["transaction_id"],
                    "expected_revision": inspected["revision"],
                    "from_account": "equity:unclassified",
                    "to_account": "expenses:synthetic",
                },
            )
            inspected = json.loads(await call("inspect_transactions", {"query": "Synthetic categorize me"}))
            txn = inspected["transactions"][0]
            await call(
                "update_transaction",
                {
                    "transaction_id": txn["transaction_id"],
                    "expected_revision": inspected["revision"],
                    "journal_entry": txn["journal_entry"].replace("Synthetic categorize me", "Synthetic corrected"),
                },
            )
            await call("rename_account", {"old_account": "expenses:synthetic", "new_account": "expenses:renamed"})
            assert "expenses:renamed" in root.ledger.account_names()
            assert "expenses:renamed" not in root.for_book(other["id"]).ledger.account_names()
            manual = json.loads(
                await call("add_manual_account", {"name": "Synthetic cash", "account": "assets:synthetic-cash"})
            )
            assert manual["book_id"] == "default"
            preview = json.loads(
                await call(
                    "preview_statement_import",
                    {
                        "account": "assets:synthetic-cash",
                        "filename": "statement.csv",
                        "csv_content": "date,amount,description,id\n2026-08-18,10,Synthetic cash income,one\n",
                        "rules": "skip 1\nfields date, amount, description, id\naccount1 assets:filedrop\ncode %id\n",
                    },
                )
            )
            assert preview["transaction_count"] == 1
            await call("commit_statement_import", {"account": "assets:synthetic-cash", "file": preview["file"]})
            await call(
                "record_statement_balance", {"account": "assets:synthetic-cash", "date": "2026-08-18", "balance": "10"}
            )
            assert "manual" in await call("list_feeds")
            assert "simplefin" in await call("list_feed_types")
            # The statement and balance each started a background refresh. check_book reads the journal without
            # the writer's lock, so let them finish rather than read a batch halfway through.
            for _ in range(500):
                if "manual" not in root.sync._active:
                    break
                await asyncio.sleep(0.02)
            await call("check_book")
            agents.revoke(owner, connection["id"])
            assert (
                await session.call_tool(
                    "rename_account", {"old_account": "expenses:renamed", "new_account": "expenses:revoked"}
                )
            ).isError

    asyncio.run(run())


def test_agent_tools_do_not_grant_identity_admin_and_do_not_echo_invalid_secret(declared_client):
    root = declared_client.app.state.ctx
    _, token = AgentService(root.db).create(Principal("operator", "Operator", "cookie-shared"), "Helper")
    headers = {"Authorization": f"Bearer {token}"}
    for path in ("/v1/users", "/settings/agents", "/v1/connectors"):
        assert declared_client.get(path, headers=headers).status_code in (401, 403)
    r = declared_client.post(
        "/v1/books/default/tools/connect_bitcoin_wallet",
        headers=headers,
        json={"settings": {"rpc_auth": "synthetic-secret", "xpub": ["invalid"]}},
    )
    assert r.status_code == 404
    assert "synthetic-secret" not in r.text
    r = declared_client.post(
        "/v1/books/default/tools/connect_feed",
        headers=headers,
        json={"kind": "strike", "values": {"key": {"secret": "synthetic-secret"}}},
    )
    assert r.status_code == 404 and "synthetic-secret" not in r.text


def test_mcp_pagination_pins_revision_and_preserves_book_scope(declared_client):
    root = declared_client.app.state.ctx
    other = root.books.create("Hidden")
    owner = Principal("operator", "Operator", "cookie-shared")
    _, token = AgentService(root.db).create(owner, "Scoped inspector", book_ids=["default"])
    for i in range(3):
        assert root.tools.add_transaction(
            "2026-08-18", f"Paged purchase {i}", 1, "assets:bank:checking", "equity:unclassified"
        ).startswith("Recorded:")

    def send(method, url, headers, body, params):
        response = declared_client.request(method, url, headers=headers, json=body, params=params)
        return response.status_code, response.json()

    client = TallyClient("http://testserver", token, send, book="default")

    async def run():
        async with create_connected_server_and_client_session(build_server(client)) as session:
            tool = next(t for t in (await session.list_tools()).tools if t.name == "inspect_transactions")
            assert {"offset", "expected_revision"} <= tool.inputSchema["properties"].keys()
            result = await session.call_tool("inspect_transactions", {"query": "Paged purchase", "limit": 2})
            assert not result.isError
            first = json.loads(result.content[0].text)
            assert first["total"] == 3 and first["returned"] == 2 and first["has_more"] is True
            args = {
                "query": "Paged purchase",
                "limit": 2,
                "offset": first["next_offset"],
                "expected_revision": first["revision"],
            }
            result = await session.call_tool("inspect_transactions", args)
            assert not result.isError
            last = json.loads(result.content[0].text)
            assert last["returned"] == 1 and last["has_more"] is False
            assert last["transactions"][0]["description"] == "Paged purchase 0"
            assert (await session.call_tool("inspect_transactions", {**args, "book": other["id"]})).isError
            root.tools.add_transaction("2026-08-17", "Late sync", 1, "assets:bank:checking", "equity:unclassified")
            rejected = await session.call_tool("inspect_transactions", args)
            assert rejected.isError and "book changed" in rejected.content[0].text

    asyncio.run(run())


def test_mcp_exact_id_edits_are_scoped_and_keep_provenance(declared_client):
    root = declared_client.app.state.ctx
    other = root.books.create("Hidden")
    owner = Principal("operator", "Operator", "cookie-shared")
    _, token = AgentService(root.db).create(owner, "Scoped editor", book_ids=["default"])
    assert root.tools.import_transaction(
        "2026-08-18",
        "Keyed purchase",
        [
            {"account": "assets:bank:checking", "amount": "-10", "currency": "USD"},
            {"account": "equity:unclassified", "amount": "10", "currency": "USD"},
        ],
        "fixture:Exact.ID-1",
    ).startswith("Recorded:")

    def send(method, url, headers, body, params):
        response = declared_client.request(method, url, headers=headers, json=body, params=params)
        return response.status_code, response.json()

    client = TallyClient("http://testserver", token, send, book="default")

    async def run():
        async with create_connected_server_and_client_session(build_server(client)) as session:
            inspected = await session.call_tool("inspect_transactions", {"ext_id": "fixture:Exact.ID-1"})
            spec = next(t for t in (await session.list_tools()).tools if t.name == "inspect_transactions")
            assert spec.inputSchema["properties"]["ext_id"]["type"] == "string"
            assert (
                await session.call_tool("inspect_transactions", {"ext_id": "fixture:Exact.ID-1", "book": other["id"]})
            ).isError
            absent = await session.call_tool("inspect_transactions", {"ext_id": "Exact.ID-1"})
            assert json.loads(absent.content[0].text)["total"] == 0
            both = await session.call_tool("inspect_transactions", {"ext_id": "fixture:Exact.ID-1", "query": "Keyed"})
            assert both.isError
            read = json.loads(inspected.content[0].text)
            args = {
                "ext_id": "fixture:Exact.ID-1",
                "expected_revision": read["revision"],
                "from_account": "equity:unclassified",
                "to_account": "expenses:keyed",
                "ensure_account": True,
            }
            assert (await session.call_tool("categorize_transaction", {**args, "book": other["id"]})).isError
            assert not (await session.call_tool("categorize_transaction", args)).isError
            assert "expenses:keyed" in root.ledger.account_names(declared_only=True)
            assert "expenses:keyed" not in root.for_book(other["id"]).ledger.account_names(declared_only=True)
            assert (await session.call_tool("categorize_transaction", args)).isError
            inspected = await session.call_tool("inspect_transactions", {"ext_id": "fixture:Exact.ID-1"})
            read = json.loads(inspected.content[0].text)
            row = read["transactions"][0]
            update = {
                "ext_id": row["ext_id"],
                "expected_revision": read["revision"],
                "journal_entry": row["journal_entry"].replace("Keyed purchase", "Corrected keyed purchase"),
            }
            assert not (await session.call_tool("update_transaction", update)).isError
            final = json.loads(root.tools.inspect_transactions("fixture:Exact.ID-1"))["transactions"][0]
            assert final["ext_id"] == "fixture:Exact.ID-1"
            assert final["description"] == "Corrected keyed purchase"
            assert any(p["account"] == "expenses:keyed" for p in final["postings"])

    asyncio.run(run())


def test_mcp_batch_categorization_is_scoped_and_reports_per_item_results(declared_client):
    root = declared_client.app.state.ctx
    other = root.books.create("Hidden batch book")
    owner = Principal("operator", "Operator", "cookie-shared")
    _, token = AgentService(root.db).create(owner, "Batch editor", book_ids=["default"])
    assert root.tools.import_transaction(
        "2026-08-18",
        "Batch fixture",
        [
            {"account": "assets:bank:checking", "amount": "-10", "currency": "USD"},
            {"account": "equity:unclassified", "amount": "10", "currency": "USD"},
        ],
        "fixture:batch",
    ).startswith("Recorded:")

    def send(method, url, headers, body, params):
        response = declared_client.request(method, url, headers=headers, json=body, params=params)
        return response.status_code, response.json()

    client = TallyClient("http://testserver", token, send, book="default")

    async def run():
        async with create_connected_server_and_client_session(build_server(client)) as session:
            tools = (await session.list_tools()).tools
            schema = next(t.inputSchema for t in tools if t.name == "categorize_many")
            assert schema["properties"]["items"]["type"] == "array"
            first = json.loads((await session.call_tool("inspect_transactions", {})).content[0].text)
            args = {
                "items": [
                    {"ext_id": "fixture:batch", "to_account": "expenses:batch"},
                    {"ext_id": "fixture:absent", "to_account": "expenses:batch"},
                ],
                "expected_revision": first["revision"],
                "ensure_accounts": True,
            }
            assert (await session.call_tool("categorize_many", {**args, "book": other["id"]})).isError
            result = await session.call_tool("categorize_many", args)
            assert not result.isError
            report = json.loads(result.content[0].text)
            assert [r["status"] for r in report["results"]] == ["applied", "rejected"]
            args["expected_revision"] = report["revision"]
            retry = json.loads((await session.call_tool("categorize_many", args)).content[0].text)
            assert [r["status"] for r in retry["results"]] == ["skipped_already_satisfied", "rejected"]
            assert "expenses:batch" not in root.for_book(other["id"]).ledger.account_names()

    asyncio.run(run())
