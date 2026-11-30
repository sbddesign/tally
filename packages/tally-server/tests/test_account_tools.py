import asyncio

from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session
from tally_agent.client import TallyClient
from tally_agent.mcp import build_server
from tally_server.agents import AgentService
from tally_server.auth import Principal


def test_agent_mcp_create_then_import_is_book_scoped_and_revocable(declared_client):
    app = declared_client.app
    root = app.state.ctx
    other = root.books.create("Other")
    service = AgentService(root.db)
    actor = Principal("operator", "Operator", "cookie-shared")
    connection, token = service.create(actor, "Synthetic helper")
    http = TestClient(app)

    def send(method, url, headers, body, params):
        response = http.request(method, url, headers=headers, json=body, params=params)
        return response.status_code, response.json()

    client = TallyClient("http://testserver", token, send, book="default")

    async def run():
        async with create_connected_server_and_client_session(build_server(client)) as session:
            manifest = await session.list_tools()
            tool = next(t for t in manifest.tools if t.name == "add_account")
            assert tool.inputSchema["required"] == ["account"]
            for account in [
                "assets:self-custody:phoenix",
                "expenses:fees:lightning",
                "expenses:tips",
                "income:consulting",
                "liabilities:loans:personal",
                "equity:contributions",
            ]:
                response = await session.call_tool("add_account", {"account": account})
                assert not response.isError and "Created account" in response.content[0].text
                assert account in client.call_tool("list_accounts")
                assert "$0.00" in client.call_tool("account_balance", account=account)
                assert account not in root.for_book(other["id"]).ledger.account_names(declared_only=True)
            result = await session.call_tool("add_account", {"account": "assets:self-custody:phoenix"})
            assert "already declared" in result.content[0].text
            result = await session.call_tool(
                "import_transaction",
                {
                    "date": "2026-08-18",
                    "description": "Synthetic tip",
                    "ext_id": "phoenix:tip-58",
                    "postings": [
                        {"account": "assets:self-custody:phoenix", "amount": "-1008000", "currency": "msat"},
                        {"account": "expenses:fees:lightning", "amount": "8000", "currency": "msat"},
                        {"account": "expenses:tips", "amount": "1000000", "currency": "msat"},
                    ],
                },
            )
            assert not result.isError, result.content
            root.ledger.check()
            service.revoke(actor, connection["id"])
            result = await session.call_tool("add_account", {"account": "expenses:revoked"})
            assert result.isError
            assert "expenses:revoked" not in root.ledger.account_names(declared_only=True)

    asyncio.run(run())
