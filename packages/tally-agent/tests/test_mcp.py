import asyncio
import subprocess
import sys

import pytest
from mcp.shared.memory import create_connected_server_and_client_session
from tally_agent.client import TallyClient, TallyError
from tally_agent.mcp import build_server, serve


def test_mcp_protocol_discovers_tools_forwards_book_and_reports_revocation():
    seen = []
    revoked = False

    def send(method, url, headers, body, params):
        seen.append((method, url, headers, body))
        if revoked:
            return 401, {"error": {"code": "unauthorized", "message": "revoked"}}
        if method == "GET":
            return 200, {
                "tools": [
                    {
                        "name": "balance",
                        "description": "Read an account balance.",
                        "params": [
                            {"name": "account", "type": "string", "required": True, "default": None},
                            {"name": "amount", "type": "number", "required": False, "default": None},
                        ],
                    }
                ]
            }
        return 200, {"result": "$42.00"}

    async def run():
        nonlocal revoked
        client = TallyClient("http://tally.test", "dedicated-token", send, book="household")
        async with create_connected_server_and_client_session(build_server(client)) as session:
            tools = await session.list_tools()
            assert tools.tools[0].inputSchema["required"] == ["account"]
            result = await session.call_tool("balance", {"account": "assets:checking"})
            assert result.content[0].text == "$42.00" and not result.isError
            assert seen[-1] == (
                "POST",
                "http://tally.test/v1/books/household/tools/balance",
                {
                    "Accept": "application/json",
                    "Authorization": "Bearer dedicated-token",
                },
                {"account": "assets:checking"},
            )
            result = await session.call_tool("balance", {"account": "assets:bitcoin", "amount": "0.01 BTC"})
            assert not result.isError and seen[-1][-1]["amount"] == "0.01 BTC"
            revoked = True
            result = await session.call_tool("balance", {"account": "assets:checking"})
            assert result.isError and "revoked" in result.content[0].text

    asyncio.run(run())


def test_mcp_refuses_to_start_with_the_shared_key():
    client = TallyClient("http://tally.test", "shared", lambda *args: (200, {"kind": "operator"}))
    with pytest.raises(TallyError, match="dedicated credential"):
        asyncio.run(serve(client))


def test_mcp_configuration_does_not_import_model_providers():
    code = """
import sys
from tally_agent.config import ServerConfig
from tally_agent.mcp import build_server
assert 'dspy' not in sys.modules and 'litellm' not in sys.modules
"""
    subprocess.run([sys.executable, "-c", code], check=True, capture_output=True, timeout=15)
