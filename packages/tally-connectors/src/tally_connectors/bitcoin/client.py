"""Minimal Bitcoin Core JSON-RPC client.

Auth is HTTP basic: either `rpcuser:rpcpassword` (the connector secret) or the
node's `.cookie` file, which holds exactly that shape and is re-read on every
client so a bitcoind restart (which rotates the cookie) does not break syncs.
Wallet RPCs go to `/wallet/<name>`; node RPCs to `/`. Amounts are parsed as
Decimal straight from the JSON text so satoshis never pass through a float.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx

from ..base import ConnectorError, Forbidden

DEFAULT_RPC_URL = "http://127.0.0.1:8332"
DEFAULT_TIMEOUT = 120.0  # listsinceblock on a big wallet can take a while
INVALID_RPC_REPLY = "Could not complete Bitcoin Core RPC; check the node URL and credentials."
_HIDE_PASSWORD = re.compile(r"//([^/:@]+):[^@]*@")


class RpcError(ConnectorError):
    """A JSON-RPC level error from Bitcoin Core, with its numeric code."""

    def __init__(self, code: int, message: str, method: str):
        super().__init__(_explain(code, message, method))
        self.code = code
        self.rpc_message = message


def _explain(code: int, message: str, method: str) -> str:
    if code == -28:
        return f"Bitcoin Core is still starting up ({message}); try again in a minute"
    if code == -18:
        return f"Bitcoin Core has no such wallet ({message}); run `tally-server bitcoin add …` to create it"
    if code == -4 and "rescan" in message.lower():
        return f"Bitcoin Core is busy rescanning ({message}); try again later"
    if code == -4 and "prune" in message.lower():
        return (
            "the wallet birthday is older than this pruned node's history; use an unpruned node or a later "
            "birthday (older history then lands in the opening balance)"
        )
    return f"Bitcoin Core rejected {method} (code {code}): {message}"


def read_cookie(path: str | Path) -> tuple[str, str]:
    try:
        text = Path(path).read_text(encoding="utf-8").strip()
    except OSError as e:
        raise ConnectorError(f"cannot read the Bitcoin Core cookie file {path}: {e.strerror or e}") from e
    user, sep, password = text.partition(":")
    if not sep or not password:
        raise ConnectorError(f"{path} does not look like a Bitcoin Core cookie file (expected user:password)")
    return user, password


def parse_auth(secret: str) -> tuple[str, str]:
    user, sep, password = (secret or "").strip().partition(":")
    if not sep or not user:
        raise ConnectorError(
            "Bitcoin Core RPC credentials must be rpcuser:rpcpassword (or point cookie_file at .cookie)"
        )
    return user, password


class BitcoinRpc:
    def __init__(
        self,
        url: str = DEFAULT_RPC_URL,
        auth: tuple[str, str] | None = None,
        *,
        cookie_file: str | None = None,
        wallet: str | None = None,
        http: httpx.Client | None = None,
        timeout: float | None = DEFAULT_TIMEOUT,
    ):
        self.url = url.rstrip("/")
        self.auth = read_cookie(cookie_file) if cookie_file else auth
        if self.auth is None:
            raise ConnectorError("no Bitcoin Core RPC credentials: give rpcuser:rpcpassword or a cookie file")
        self.wallet = wallet
        self.http = http or httpx.Client(timeout=timeout)
        self.requests = 0
        self._id = 0

    def for_wallet(self, name: str) -> BitcoinRpc:
        """A view of the same node scoped to one wallet; shares the connection and the request counter."""
        other = BitcoinRpc.__new__(BitcoinRpc)
        other.__dict__.update(self.__dict__)
        other.wallet = name
        other._parent = self
        return other

    def _count(self) -> None:
        self.requests += 1
        parent = getattr(self, "_parent", None)
        if parent is not None:
            parent.requests += 1

    def call(self, method: str, *, timeout: float | None | object = ..., **params: Any) -> Any:
        self._id += 1
        endpoint = f"{self.url}/wallet/{self.wallet}" if self.wallet else f"{self.url}/"
        body = {"jsonrpc": "2.0", "id": self._id, "method": method, "params": params}
        kwargs: dict[str, Any] = {} if timeout is ... else {"timeout": timeout}
        try:
            r = self.http.post(
                endpoint,
                content=json.dumps(body),
                headers={"content-type": "application/json"},
                auth=self.auth,
                **kwargs,
            )
        except httpx.HTTPError as e:
            raise ConnectorError(INVALID_RPC_REPLY) from e
        self._count()
        if r.status_code in (401, 403):
            raise Forbidden(INVALID_RPC_REPLY)
        try:
            payload = json.loads(r.text, parse_float=Decimal)
        except ValueError as e:
            raise ConnectorError(INVALID_RPC_REPLY) from e
        if not isinstance(payload, dict) or payload.get("id") != body["id"]:
            raise ConnectorError(INVALID_RPC_REPLY)
        err = payload.get("error") if isinstance(payload, dict) else None
        if err:
            if not isinstance(err, dict) or type(err.get("code")) is not int or not isinstance(err.get("message"), str):
                raise ConnectorError(INVALID_RPC_REPLY)
            raise RpcError(err["code"], err["message"], method)
        if r.status_code != 200 or "result" not in payload:
            raise ConnectorError(INVALID_RPC_REPLY)
        return payload.get("result")

    @property
    def display_url(self) -> str:
        return _HIDE_PASSWORD.sub(r"//\1:***@", self.url)
