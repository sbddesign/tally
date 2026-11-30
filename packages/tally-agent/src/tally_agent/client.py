"""HTTP client for the tally server.

All traffic goes through `TallyClient.request()`, which delegates the actual
I/O to a `send(method, url, headers, json, params) -> (status_code, body)`
callable. The default sends over a shared `httpx.Client`; the eval harness
installs a per-thread override (`client.use(send)`) that routes into an
in-process FastAPI app instead, so parallel eval cases each get their own
server without any sockets.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import httpx

Send = Callable[[str, str, dict[str, str], Any, Any], tuple[int, Any]]

TIMEOUT_SECONDS = 90.0

_http: httpx.Client | None = None
_http_lock = threading.Lock()


def _shared_http() -> httpx.Client:
    global _http
    with _http_lock:
        if _http is None:
            _http = httpx.Client(timeout=TIMEOUT_SECONDS)
        return _http


def _decode(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return response.text


def http_send(method: str, url: str, headers: dict[str, str], json: Any, params: Any) -> tuple[int, Any]:
    """Default transport: a real HTTP request over the module-level httpx client."""
    r = _shared_http().request(method, url, headers=headers, json=json, params=params)
    return r.status_code, _decode(r)


class TallyError(Exception):
    """A non-2xx API response, carrying the server's {"error": {"code", "message"}}."""

    def __init__(self, code: str, message: str, status: int | None = None):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status = status


class TallyUnreachable(TallyError):
    """The server could not be reached at all (connection refused, DNS, timeout)."""

    def __init__(self, url: str, exc: BaseException):
        super().__init__("unreachable", f"cannot reach the tally server at {url}: {exc}")
        self.url = url

    def __str__(self) -> str:
        return self.message


class TallyClient:
    def __init__(self, base_url: str, token: str = "", send: Send | None = None, *, book: str | None = None):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.book = book
        self._default_send: Send = send or http_send
        self._local = threading.local()

    # ------------------------------------------------------------ transport
    def use(self, send: Send) -> None:
        """Route this thread's requests through `send` (see the eval harness)."""
        self._local.send = send

    def clear(self) -> None:
        """Drop this thread's override and go back to the default transport."""
        self._local.send = None

    @property
    def send(self) -> Send:
        return getattr(self._local, "send", None) or self._default_send

    def url(self, path: str) -> str:
        return f"{self.base_url}{path}"

    def request(self, method: str, path: str, json: Any = None, params: Any = None, *, auth: bool = True) -> dict:
        headers = {"Accept": "application/json"}
        if auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        url = self.url(path)
        try:
            status, body = self.send(method, url, headers, json, params)
        except (httpx.HTTPError, OSError) as e:
            raise TallyUnreachable(self.base_url, e) from e
        if 200 <= status < 300:
            return body if isinstance(body, dict) else {"result": body}
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            err = body["error"]
            raise TallyError(str(err.get("code", f"http_{status}")), str(err.get("message", "")), status)
        raise TallyError(f"http_{status}", str(body)[:200], status)

    # -------------------------------------------------------------- methods
    def health(self) -> dict:
        return self.request("GET", "/healthz", auth=False)

    def ping(self) -> bool:
        try:
            return bool(self.health().get("ok"))
        except TallyError:
            return False

    def books(self) -> list[dict]:
        return self.request("GET", "/v1/books")["books"]

    def select_book(self, book_id: str | None = None) -> dict:
        books = self.books()
        if book_id is None:
            if len(books) != 1:
                raise TallyError("book_required", "Select a book with --book ID or /book")
            book_id = books[0]["id"]
        book = next((b for b in books if b["id"] == book_id), None)
        if book is None:
            raise TallyError("not_found", f"Unknown book {book_id!r}")
        self.book = book_id
        return book

    def _ledger_path(self, suffix: str) -> str:
        return f"/v1/books/{quote(self.book, safe='')}{suffix}" if self.book else f"/v1{suffix}"

    def today(self) -> str:
        return str(self.request("GET", self._ledger_path("/today"))["today"])

    def tools_manifest(self) -> list[dict]:
        return list(self.request("GET", self._ledger_path("/tools"))["tools"])

    def call_tool(self, name: str, /, **kwargs: Any) -> str:
        """Call one accounting tool. Errors come back as an `ERROR: ...` string, never raised,
        so the model sees them as an observation (the same contract the in-process tools had)."""
        try:
            return str(self.request("POST", self._ledger_path(f"/tools/{name}"), json=kwargs)["result"])
        except TallyError as e:
            return f"ERROR: {e}"


def warn_if_version_mismatch(client: TallyClient) -> str | None:
    """Compare this agent's version with the server's /healthz version; return a warning (also printed to stderr)."""
    import sys

    from . import __version__

    try:
        server_version = str(client.health().get("version") or "")
    except Exception:  # noqa: BLE001 — unreachable servers are reported elsewhere
        return None
    if not server_version or server_version == __version__:
        return None
    msg = f"warning: tally server is version {server_version}, this agent is {__version__}; re-run the installer from the server to update"
    print(msg, file=sys.stderr)
    return msg
