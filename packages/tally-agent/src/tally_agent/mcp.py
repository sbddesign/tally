"""A local stdio envelope over tally's authenticated tool API. No ledger or model lives here."""

import asyncio
import copy
import json
from urllib.parse import quote

from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from . import __version__
from .client import TallyClient, TallyError


def schema(tool: dict) -> dict:
    if "inputSchema" in tool:
        return tool["inputSchema"]
    properties = {}
    required = []
    for param in tool["params"]:
        # The HTTP coercer accepts currency text for numeric amounts (e.g. "0.01 BTC").
        kind = ["number", "string"] if param["type"] == "number" else param["type"]
        properties[param["name"]] = dict(param.get("schema", {"type": kind}))
        if param["required"]:
            required.append(param["name"])
        elif param["default"] is not None:
            properties[param["name"]]["default"] = param["default"]
    return {"type": "object", "properties": properties, "required": required, "additionalProperties": False}


def build_server(client: TallyClient) -> Server:
    server = Server("tally", version=__version__)

    def book_path(book: str | None, suffix: str) -> str:
        target = book if book is not None else client.book
        if target is None:
            books = client.books()
            if len(books) != 1:
                raise TallyError("book_required", "Call list_books, then pass book with the intended book ID.")
            target = books[0]["id"]
        if not isinstance(target, str) or not target:
            raise TallyError("validation", "book must be a non-empty book ID")
        return f"/v1/books/{quote(target, safe='')}{suffix}"

    def manifest():
        # The tool contract is shared across books. Discover it without selecting a default for writes.
        target = client.book
        if target is None:
            books = client.books()
            if not books:
                return []
            target = books[0]["id"]
        return client.request("GET", book_path(target, "/tools"))["tools"]

    @server.list_tools()
    async def listing():
        tools = []
        for tool in await asyncio.to_thread(manifest):
            inputs = copy.deepcopy(schema(tool))
            inputs["properties"]["book"] = {
                "type": "string",
                "description": "Book ID from list_books. Required when no configured default and multiple books exist.",
            }
            tools.append(types.Tool(name=tool["name"], description=tool["description"], inputSchema=inputs))
        tools.append(
            types.Tool(
                name="list_books",
                description="List available books and their IDs before choosing the book for an accounting tool call.",
                inputSchema={"type": "object", "properties": {}, "additionalProperties": False},
            )
        )
        return tools

    @server.call_tool()
    async def call(name: str, arguments: dict):
        try:
            if name == "list_books":
                if arguments:
                    raise TallyError("validation", "list_books takes no arguments")
                books = await asyncio.to_thread(client.books)
                books = [
                    {
                        **book,
                        "default": book["id"] == client.book if client.book is not None else len(books) == 1,
                        "configured_default": book["id"] == client.book,
                    }
                    for book in books
                ]
                return types.CallToolResult(content=[types.TextContent(type="text", text=json.dumps(books))])
            args = dict(arguments)
            if "book" in args and (not isinstance(args["book"], str) or not args["book"]):
                raise TallyError("validation", "book must be a non-empty book ID")
            path = await asyncio.to_thread(book_path, args.pop("book", None), f"/tools/{quote(name, safe='')}")
            # Revalidate the credential on every call at the HTTP boundary; never cache tool results.
            result = await asyncio.to_thread(client.request, "POST", path, json=args)
            value = result["result"]
            text = value if isinstance(value, str) else json.dumps(value)
            return types.CallToolResult(
                content=[types.TextContent(type="text", text=text)], isError=text.startswith("ERROR:")
            )
        except TallyError as error:
            return types.CallToolResult(content=[types.TextContent(type="text", text=str(error))], isError=True)

    return server


async def serve(client: TallyClient):
    principal = await asyncio.to_thread(client.request, "GET", "/v1/me")
    if principal.get("kind") != "agent":
        raise TallyError(
            "agent_required",
            "Create a dedicated credential in Settings → Agent connections; do not use the shared API key.",
        )
    # Validate a configured default, but leave an unconfigured multi-book server available for discovery.
    if client.book is not None:
        await asyncio.to_thread(client.select_book, client.book)
    server = build_server(client)
    async with stdio_server() as streams:
        await server.run(*streams, server.create_initialization_options())
