"""Release smoke test: installed entrypoint -> real MCP stdio -> synthetic authenticated book HTTP API."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

TOKEN = "synthetic-release-check"
requests = []


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def respond(self, data):
        requests.append((self.command, self.path, self.headers.get("Authorization")))
        payload = json.dumps(data).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        routes = {
            "/v1/me": {"kind": "agent"},
            "/v1/books": {"books": [{"id": "release-check", "name": "Synthetic book"}]},
            "/v1/books/release-check/tools": {
                "tools": [{"name": "list_accounts", "description": "List synthetic accounts.", "params": []}]
            },
        }
        if self.path not in routes:
            self.send_error(404)
        else:
            self.respond(routes[self.path])

    def do_POST(self):
        if self.path != "/v1/books/release-check/tools/list_accounts":
            self.send_error(404)
            return
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.respond({"result": "assets:synthetic-checking"})


async def check(port):
    params = StdioServerParameters(
        command="tally-agent",
        args=["mcp"],
        env={"TALLY_URL": f"http://127.0.0.1:{port}", "TALLY_API_TOKEN": TOKEN, "TALLY_BOOK": "release-check"},
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        listing = await session.list_tools()
        assert [tool.name for tool in listing.tools] == ["list_accounts", "list_books"]
        books = await session.call_tool("list_books", {})
        assert not books.isError
        assert json.loads(books.content[0].text) == [
            {"id": "release-check", "name": "Synthetic book", "default": True, "configured_default": True}
        ]
        result = await session.call_tool("list_accounts", {})
        assert not result.isError and result.content[0].text == "assets:synthetic-checking"
    assert requests and all(auth == f"Bearer {TOKEN}" for _, _, auth in requests)
    assert requests[-1][:2] == ("POST", "/v1/books/release-check/tools/list_accounts")


def main():
    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            asyncio.run(asyncio.wait_for(check(server.server_port), timeout=30))
        finally:
            server.shutdown()
            worker.join()
    print("MCP wheel: initialize, tools/list, book discovery and tools/call passed with authenticated book routing")


if __name__ == "__main__":
    main()
