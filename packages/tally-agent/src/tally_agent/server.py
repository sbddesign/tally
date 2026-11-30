"""JSON-lines server used by the Rust TUI (see PROTOCOL.md at the repo root)."""

from __future__ import annotations

import functools
import inspect
import json
import secrets
import sys
import threading
import time
import traceback

import dspy

from .agent import AccountingAgent, Conversation, configure_lm, load_optimized_prompt
from .approval import DeletionRequest
from .client import TallyClient, TallyError
from .config import ModelConfig, ServerConfig
from .tools import BoundedTool, build_tools

_out_lock = threading.Lock()


def emit(**msg) -> None:
    with _out_lock:
        sys.stdout.write(json.dumps(msg) + "\n")
        sys.stdout.flush()


def log(text: str) -> None:
    sys.stderr.write(text.rstrip() + "\n")
    sys.stderr.flush()


def _wrap_tool(tool: dspy.Tool, state: dict) -> dspy.Tool:
    """Wrap a tool so every call streams tool_call / tool_result events."""
    fn = tool.func

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            shown = dict(inspect.signature(fn).bind_partial(*args, **kwargs).arguments)
        except TypeError:
            shown = {"args": list(args), "kwargs": kwargs}
        emit(type="tool_call", id=state.get("id"), book_id=state.get("book_id"), tool=tool.name, args=shown)
        result = fn(*args, **kwargs)
        emit(type="tool_result", id=state.get("id"), book_id=state.get("book_id"), tool=tool.name, result=str(result))
        return result

    return BoundedTool(wrapper, name=tool.name, desc=tool.desc, args=tool.args, arg_types=tool.arg_types)


class BookSession:
    """One terminal's conversations; a busy request owns its book until it completes."""

    def __init__(self, client: TallyClient, cfg: ModelConfig) -> None:
        self.client = client
        self.cfg = cfg
        self.conversations = {}
        self.active = None
        self.state = {"id": None, "book_id": None}
        self.lock = threading.RLock()
        self.busy = False
        self.stopped = False
        self.pending = None
        self.approval_timeout = 120.0

    def approve(self, request: DeletionRequest) -> bool:
        with self.lock:
            if self.stopped or not self.busy or request.book_id != self.state["book_id"] or self.pending:
                return False
            pending = {
                "request_id": secrets.token_urlsafe(24),
                "id": self.state["id"],
                "book_id": request.book_id,
                "event": threading.Event(),
                "approved": False,
                "deadline": time.monotonic() + self.approval_timeout,
            }
            self.pending = pending
            fields = {k: pending[k] for k in ("request_id", "id", "book_id")}
            emit(
                type="approval_request",
                **fields,
                tool=request.tool,
                args=json.loads(request.arguments_json),
                summary=request.summary,
            )
        # stdin must stay available for the response; never wait with the session lock.
        try:
            pending["event"].wait(self.approval_timeout)
            with self.lock:
                return bool(
                    self.pending is pending
                    and pending["approved"]
                    and not self.stopped
                    and time.monotonic() < pending["deadline"]
                )
        finally:
            with self.lock:
                if self.pending is pending:
                    self.pending = None
                emit(type="approval_closed", **fields)

    def respond_to_approval(self, msg: dict) -> bool:
        with self.lock:
            pending = self.pending
            if (
                not pending
                or pending["event"].is_set()
                or self.stopped
                or time.monotonic() >= pending["deadline"]
                or any(
                    type(msg.get(k)) is not type(pending[k]) or msg.get(k) != pending[k]
                    for k in ("request_id", "id", "book_id")
                )
                or type(msg.get("approved")) is not bool
            ):
                return False
            pending["approved"] = msg["approved"]
            pending["event"].set()
            return True

    def shutdown(self) -> None:
        with self.lock:
            self.stopped = True
            if self.pending:
                self.pending["approved"] = False
                self.pending["event"].set()

    def select(self, book_id: str | None) -> dict:
        with self.lock:
            if self.busy:
                raise TallyError("conflict", "Wait for the active request before switching books")
            book = self.client.select_book(book_id)
            if book["id"] not in self.conversations:
                bound = TallyClient(self.client.base_url, self.client.token, send=self.client.send, book=book["id"])
                manifest = bound.tools_manifest()
                tools = [_wrap_tool(t, self.state) for t in build_tools(bound, manifest, approve=self.approve)]
                agent = AccountingAgent(tools)
                load_optimized_prompt(agent, self.cfg.optimized_prompt_path(), manifest)
                self.conversations[book["id"]] = Conversation(bound, self.cfg, agent=agent)
            self.active = book
            self.state["book_id"] = book["id"]
            return book

    def reset(self) -> None:
        with self.lock:
            if self.busy:
                raise TallyError("conflict", "Wait for the active request before resetting")
            if self.active:
                self.conversations[self.active["id"]].reset()

    def ask(self, msg: dict) -> threading.Thread:
        with self.lock:
            if self.stopped:
                raise TallyError("conflict", "Agent is shutting down")
            if self.busy:
                raise TallyError("conflict", "A request is already running")
            if self.active is None:
                raise TallyError("book_required", "Select a book with /book before asking")
            if msg.get("book_id", self.active["id"]) != self.active["id"]:
                raise TallyError("conflict", "Request book does not match the selected book")
            text = (msg.get("text") or "").strip()
            if not text:
                raise TallyError("validation", "empty message")
            self.busy = True
            self.state["id"] = msg.get("id")
            book_id = self.active["id"]
            convo = self.conversations[book_id]

        def work():
            fields = {"id": msg.get("id"), "book_id": book_id}
            emit(type="status", text="thinking", **fields)
            try:
                pred = convo.ask(text)
                with self.lock:
                    self.busy = False
                    emit(type="answer", text=pred.answer, **fields)
            except Exception as e:
                log(traceback.format_exc())
                with self.lock:
                    self.busy = False
                    emit(type="error", text=f"{type(e).__name__}: {e}", **fields)

        thread = threading.Thread(target=work, name="agent-request")
        thread.start()
        return thread


def serve(server: ServerConfig | None = None) -> int:
    cfg = ModelConfig()
    srv = server or ServerConfig()
    client = TallyClient(srv.url, srv.token, book=srv.book)
    session = BookSession(client, cfg)
    worker = None
    try:
        configure_lm(cfg)
        server_ok = client.ping()
        books = client.books() if server_ok else []
        today = None
        if srv.book or len(books) == 1:
            book = session.select(srv.book)
            today = client.today()
        else:
            book = None
        emit(type="ready", model=cfg.model, server=srv.url, server_ok=server_ok, today=today)
        emit(type="books", books=books)
        if book:
            emit(type="book_selected", book_id=book["id"], name=book["name"])
    except Exception as e:
        emit(type="error", id=None, text=f"failed to start agent: {e}")
        log(traceback.format_exc())
        return 1

    for raw in sys.stdin:
        if not raw.strip():
            continue
        msg = {}
        try:
            msg = json.loads(raw)
            kind = msg.get("type")
            if kind == "quit":
                break
            if kind == "books":
                emit(type="books", books=client.books())
            elif kind == "approval_response":
                if not session.respond_to_approval(msg):
                    log("Ignored invalid or expired approval response")
            elif kind == "select_book":
                book = session.select(msg.get("book_id"))
                emit(type="book_selected", book_id=book["id"], name=book["name"])
            elif kind == "reset":
                session.reset()
            elif kind == "ask":
                worker = session.ask(msg)
            else:
                raise ValueError(f"unknown message type: {kind}")
        except Exception as e:
            emit(type="error", id=msg.get("id"), book_id=session.state.get("book_id"), text=str(e))
    session.shutdown()
    if worker:
        worker.join()
    emit(type="bye")
    return 0
