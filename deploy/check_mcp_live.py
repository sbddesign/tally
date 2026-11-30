"""Exercise an installed adapter against a real server. Standard library only; no model."""

import json
import os
import subprocess
import sys


def check(command):
    process = subprocess.Popen([command, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
    try:

        def send(message):
            process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}) + "\n")
            process.stdin.flush()

        def request(identifier, method, params):
            send({"id": identifier, "method": method, "params": params})
            while True:
                line = process.stdout.readline()
                if not line:
                    raise RuntimeError("MCP adapter exited before responding")
                response = json.loads(line)
                if response.get("id") == identifier:
                    assert "error" not in response, response
                    return response["result"]

        initial = request(
            1,
            "initialize",
            {
                "protocolVersion": "2024-11-05",
                "capabilities": {},
                "clientInfo": {"name": "tally-release-check", "version": "1"},
            },
        )
        assert initial["serverInfo"]["version"] == os.environ["TALLY_EXPECT_VERSION"]
        send({"method": "notifications/initialized"})
        listing = request(2, "tools/list", {})
        assert {"list_books", "list_accounts", "current_date"} <= {t["name"] for t in listing["tools"]}
        books = request(3, "tools/call", {"name": "list_books", "arguments": {}})
        assert not books.get("isError"), books
        assert [b["id"] for b in json.loads(books["content"][0]["text"])] == ["default"]
        result = request(4, "tools/call", {"name": "list_accounts", "arguments": {"book": "default"}})
        assert not result.get("isError") and "assets:cash" in result["content"][0]["text"], result
        print("Installed MCP: initialize, discovery and authenticated account read passed")
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


if __name__ == "__main__":
    check(sys.argv[1])
