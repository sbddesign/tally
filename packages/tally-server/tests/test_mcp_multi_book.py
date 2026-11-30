import asyncio
import json

from mcp.shared.memory import create_connected_server_and_client_session
from tally_agent.client import TallyClient
from tally_agent.mcp import build_server
from tally_server.agents import AgentService
from tally_server.auth import Principal


def test_mcp_multi_book_discovery_explicit_writes_and_revocation(declared_client):
    root = declared_client.app.state.ctx
    other = root.books.create("Business")
    agents = AgentService(root.db)
    owner = Principal("operator", "Operator", "cookie-shared")
    connection, token = agents.create(owner, "Bookkeeper")

    def send(method, url, headers, body, params):
        response = declared_client.request(method, url, headers=headers, json=body, params=params)
        return response.status_code, response.json()

    client = TallyClient("http://testserver", token, send)

    async def run():
        async with create_connected_server_and_client_session(build_server(client)) as session:
            manifest = await session.list_tools()
            assert "list_books" in {tool.name for tool in manifest.tools}
            result = await session.call_tool("list_books")
            assert {book["id"] for book in json.loads(result.content[0].text)} == {"default", other["id"]}
            assert not any(book["default"] for book in json.loads(result.content[0].text))
            args = {"account": "expenses:multi-book"}
            result = await session.call_tool("add_account", args)
            assert result.isError and "book_required" in result.content[0].text
            results = await asyncio.gather(
                *[
                    session.call_tool("add_account", {"account": f"expenses:{suffix}", "book": book})
                    for book, suffix in [("default", "personal"), (other["id"], "business")]
                ]
            )
            assert all(not r.isError for r in results)
            assert "expenses:business" not in root.ledger.account_names()
            assert "expenses:personal" not in root.for_book(other["id"]).ledger.account_names()
            assert client.book is None
            for bad in ("missing", "../default", "", None):
                result = await session.call_tool("add_account", {**args, "book": bad})
                assert result.isError
            agents.revoke(owner, connection["id"])
            for name, call_args in [("list_books", {}), ("add_account", {**args, "book": "default"})]:
                assert (await session.call_tool(name, call_args)).isError

    asyncio.run(run())


def test_mcp_lists_configured_default_and_override_does_not_change_it(declared_client):
    root = declared_client.app.state.ctx
    other = root.books.create("Business")
    _, token = AgentService(root.db).create(Principal("operator", "Operator", "cookie-shared"), "Helper")

    def send(method, url, headers, body, params):
        response = declared_client.request(method, url, headers=headers, json=body, params=params)
        return response.status_code, response.json()

    async def run():
        client = TallyClient("http://testserver", token, send, book="default")
        async with create_connected_server_and_client_session(build_server(client)) as session:
            listing = json.loads((await session.call_tool("list_books")).content[0].text)
            assert [b["id"] for b in listing if b["default"]] == ["default"]
            assert [b["id"] for b in listing if b["configured_default"]] == ["default"]
            assert not (
                await session.call_tool("add_account", {"account": "expenses:override", "book": other["id"]})
            ).isError
            assert not (await session.call_tool("add_account", {"account": "expenses:default"})).isError
            assert "expenses:override" not in root.ledger.account_names()
            assert "expenses:default" not in root.for_book(other["id"]).ledger.account_names()
            assert client.book == "default"

    asyncio.run(run())


def test_mcp_defaults_to_sole_book(declared_client):
    root = declared_client.app.state.ctx
    agents = AgentService(root.db)
    _, token = agents.create(Principal("operator", "Operator", "cookie-shared"), "Helper")

    def send(method, url, headers, body, params):
        response = declared_client.request(method, url, headers=headers, json=body, params=params)
        return response.status_code, response.json()

    async def run():
        client = TallyClient("http://testserver", token, send)
        async with create_connected_server_and_client_session(build_server(client)) as session:
            result = await session.call_tool("add_account", {"account": "expenses:sole"})
            assert not result.isError
            assert "expenses:sole" in root.ledger.account_names()
            # Adding a second book must not leave behind an implicitly cached write destination.
            root.books.create("Second")
            result = await session.call_tool("add_account", {"account": "expenses:ambiguous"})
            assert result.isError

    asyncio.run(run())
