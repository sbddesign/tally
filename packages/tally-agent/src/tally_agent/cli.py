"""Command line entry point: `tally-agent <command>`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__


def _server(args):
    from .config import ServerConfig

    srv = ServerConfig()
    if getattr(args, "book", None):
        srv.book = args.book
    if args.url:
        srv.url = args.url
    if args.token:
        srv.token = args.token
    return srv


def _client(args):
    from .client import TallyClient, warn_if_version_mismatch

    srv = _server(args)
    client = TallyClient(srv.url, srv.token, book=srv.book)
    warn_if_version_mismatch(client)
    return client


def _cmd_chat(args) -> int:
    """Minimal REPL (no TUI) — handy for debugging."""
    from .agent import Conversation, configure_lm, trajectory_events
    from .approval import terminal_approval
    from .config import ModelConfig

    cfg = ModelConfig()
    configure_lm(cfg)
    client = _client(args)
    ok = client.ping()
    print(f"model: {cfg.lm_name}   server: {client.base_url}{'' if ok else ' (unreachable)'}")
    books = client.books()
    selected = next((b for b in books if b["id"] == client.book), None)
    if client.book and selected is None:
        client.select_book(client.book)  # explicit invalid selections always fail
    if selected is None and len(books) == 1:
        selected = client.select_book()
    conversations = {}
    transcripts = {}
    while True:
        try:
            q = input(f"\n[{selected['name'] if selected else 'Choose a book: /book'}] you › ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not q:
            continue
        if q in {"/quit", "/exit"}:
            return 0
        if q == "/book" or q.startswith("/book "):
            try:
                if q == "/book":
                    books = client.books()
                    for i, book in enumerate(books, 1):
                        print(f"{i}. {book['name']} ({book['id']})")
                    choice = input("Book number or ID › ").strip()
                    book_id = (
                        books[int(choice) - 1]["id"] if choice.isdigit() and 0 < int(choice) <= len(books) else choice
                    )
                else:
                    book_id = q[6:].strip()
                selected = client.select_book(book_id)
                for question, answer in transcripts.get(book_id, []):
                    print(f"you › {question}\nagent › {answer}")
            except Exception as e:
                print(f"error: {e}")
            continue
        if selected is None:
            print("Select a book with /book before asking a question.")
            continue
        book_id = selected["id"]
        if book_id not in conversations:
            conversations[book_id] = Conversation(client, cfg, approve=terminal_approval)
        convo = conversations[book_id]
        if q == "/reset":
            convo.reset()
            transcripts[book_id] = []
            print("(conversation reset)")
            continue
        try:
            pred = convo.ask(q)
        except Exception as e:  # noqa: BLE001
            print(f"error: {e}")
            continue
        for ev in trajectory_events(pred):
            if ev["tool"] != "finish":
                print(f"  ⚙ {ev['tool']}({', '.join(f'{k}={v!r}' for k, v in (ev['args'] or {}).items())})")
                if args.verbose:
                    print("    " + str(ev["result"]).replace("\n", "\n    "))
        transcripts.setdefault(book_id, []).append((q, pred.answer))
        print(f"\nagent › {pred.answer}")


def _cmd_serve(args) -> int:
    from .server import serve

    return serve(_server(args))


def _cmd_mcp(args) -> int:
    import asyncio

    from .mcp import serve

    asyncio.run(serve(_client(args)))
    return 0


def _cmd_ask(args) -> int:
    from .agent import Conversation, configure_lm, trajectory_events
    from .approval import terminal_approval
    from .config import ModelConfig

    cfg = ModelConfig()
    configure_lm(cfg)
    client = _client(args)
    client.select_book(client.book)
    convo = Conversation(client, cfg, approve=terminal_approval)
    pred = convo.ask(" ".join(args.question))
    if args.verbose:
        for ev in trajectory_events(pred):
            print(f"  ⚙ {ev['tool']} {ev['args']}", file=sys.stderr)
    print(pred.answer)
    return 0


def _cmd_eval(args) -> int:
    from .evals.run import run_eval

    return run_eval(
        split=args.split, limit=args.limit, verbose=args.verbose, no_optimized=args.no_optimized, threads=args.threads, cache=args.cache
    )


def _cmd_optimize(args) -> int:
    from .evals.optimize import optimize, reselect

    if args.reselect:
        return reselect()
    return optimize(budget=args.budget, reflection_model=args.reflection_model, threads=args.threads)


def _cmd_tool(args) -> int:
    """Discover or call a tool directly, with structured input and scriptable exit status."""
    from .client import TallyError
    from .config import token_from_config_file

    client = _client(args)
    try:
        if not args.token and token_from_config_file(client.token):
            principal = client.request("GET", "/v1/me")
            identity = {key: principal.get(key) for key in ("kind", "name", "via", "agent_id", "book_scope")}
            print(
                "credential source: tally config file; authenticated principal: " + json.dumps(identity),
                file=sys.stderr,
            )
        manifest = client.tools_manifest()
        if args.name is None:
            if args.describe or args.json_input is not None or args.kwargs:
                raise ValueError("specify a tool name with tool arguments or --describe")
            print(json.dumps(manifest, indent=2))
            return 0
        tool = next((tool for tool in manifest if tool["name"] == args.name), None)
        if tool is None:
            raise ValueError("unknown tool; run tally-agent tool to list the live manifest")
        if args.describe:
            if args.kwargs or args.json_input is not None:
                raise ValueError("--describe does not accept execution arguments")
            print(json.dumps(tool, indent=2))
            return 0
        if args.json_input is not None:
            if args.kwargs:
                raise ValueError("use either --json or key=value arguments, not both")
            text = args.json_input
            if text == "-":
                text = sys.stdin.read()
            elif text.startswith("@"):
                text = Path(text[1:]).read_text(encoding="utf-8")
            kwargs = json.loads(text)
            if not isinstance(kwargs, dict):
                raise ValueError("--json requires one JSON object of tool arguments")
        else:
            kwargs = {}
            types = {param["name"]: param["type"] for param in tool["params"]}
            for pair in args.kwargs:
                key, sep, value = pair.partition("=")
                if not sep or not key or key in kwargs:
                    raise ValueError("use unique key=value arguments")
                # Preserve literal string IDs, amounts and revisions; only structured
                # types need JSON decoding in the compatibility key=value form.
                kwargs[key] = json.loads(value) if types.get(key) in {"array", "object", "boolean"} else value
        result = client.call_tool(args.name, **kwargs)
        print(result)
        return 1 if result.startswith("ERROR:") else 0
    except (TallyError, ValueError, OSError) as error:
        # JSON errors can echo submitted input; report the parse location, not its contents.
        if isinstance(error, json.JSONDecodeError):
            message = f"invalid JSON at line {error.lineno}, column {error.colno}"
        elif isinstance(error, OSError):
            message = "could not read JSON input file"
        else:
            message = str(error)
        print(f"ERROR: {message}", file=sys.stderr)
        return 1


def _cmd_skills(args) -> int:
    from .skill_bundles import export_skills

    return export_skills(args.output)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tally-agent", description="Local accounting agent over the tally server API.")
    p.add_argument("--version", action="version", version=f"tally-agent {__version__}")
    p.add_argument("--url", help="tally server URL (default: $TALLY_URL or http://127.0.0.1:8420)")
    p.add_argument("--token", help="API bearer token (default: $TALLY_API_TOKEN)")
    p.add_argument("--book", help="book ID (default: $TALLY_BOOK)")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("skills", help="list or export bundled general-purpose agent workflow skills (no model/server)")
    s.add_argument("--output", help="copy skills into this directory; existing customized skills are never overwritten")
    s.set_defaults(fn=_cmd_skills)

    s = sub.add_parser("chat", help="simple REPL in the terminal")
    s.add_argument("-v", "--verbose", action="store_true", help="show tool outputs")
    s.set_defaults(fn=_cmd_chat)

    s = sub.add_parser("serve", help="JSON-lines server for the TUI (see PROTOCOL.md)")
    s.set_defaults(fn=_cmd_serve)

    s = sub.add_parser("mcp", help="local stdio MCP adapter for general-purpose agents (no model)")
    s.set_defaults(fn=_cmd_mcp)

    s = sub.add_parser("ask", help="ask one question and exit")
    s.add_argument("question", nargs="+")
    s.add_argument("-v", "--verbose", action="store_true")
    s.set_defaults(fn=_cmd_ask)

    s = sub.add_parser("eval", help="run the evaluation suite against the configured model (needs the [eval] extra)")
    s.add_argument("--split", default="all", choices=["train", "val", "test", "all"])
    s.add_argument("--limit", type=int, default=None)
    s.add_argument("--threads", type=int, default=1)
    s.add_argument("-v", "--verbose", action="store_true")
    s.add_argument(
        "--no-optimized", action="store_true", help="ignore saved optimized prompts (evaluate the seed prompt)"
    )
    s.add_argument("--cache", action="store_true", help="enable DSPy caches for diagnostic runs; default gate runs disable both caches")
    s.set_defaults(fn=_cmd_eval)

    s = sub.add_parser(
        "optimize", help="run GEPA to optimize prompts for the configured model (needs the [eval] extra)"
    )
    s.add_argument(
        "--budget", default="light", help="GEPA auto budget: light | medium | heavy, or an integer of metric calls"
    )
    s.add_argument(
        "--reflection-model", default=None, help="LM string for GEPA's reflection model (default: same as the agent)"
    )
    s.add_argument("--threads", type=int, default=1)
    s.add_argument(
        "--reselect", action="store_true", help="don't run GEPA; re-pick the best candidate from the last run's logs"
    )
    s.set_defaults(fn=_cmd_optimize)

    s = sub.add_parser("tool", help="call one accounting tool on the server directly (no model)")
    s.add_argument("name", nargs="?", help="tool name; omit to print the live tool manifest")
    s.add_argument("kwargs", nargs="*", help="key=value arguments (JSON values for arrays, objects and booleans)")
    s.add_argument("--describe", action="store_true", help="print this tool's live signature without calling it")
    s.add_argument("--json", dest="json_input", help="JSON argument object, @path to a JSON file, or - for stdin")
    s.set_defaults(fn=_cmd_tool)

    args = p.parse_args(argv)
    from .client import TallyError

    try:
        return args.fn(args)
    except TallyError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
