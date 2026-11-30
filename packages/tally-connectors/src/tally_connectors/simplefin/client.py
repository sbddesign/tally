"""Minimal SimpleFIN Bridge client (https://www.simplefin.org/protocol.html).

Setup: the user creates an app connection on the bridge and gets a one-time
*setup token* (base64 of a claim URL). POSTing to the claim URL returns the
*access URL*, which embeds HTTP basic credentials and is the only secret.
"""

from __future__ import annotations

import base64
import datetime as dt
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import httpx

from ..base import ConnectorError, Forbidden, RateLimited

DEFAULT_TIMEOUT = 60.0


class SimpleFinClient:
    def __init__(self, access_url: str, *, http: httpx.Client | None = None):
        parts = urlsplit(access_url.strip())
        if not parts.scheme or not parts.netloc:
            raise ConnectorError("SimpleFIN access URL is malformed")
        self.auth = (parts.username or "", parts.password or "")
        host = parts.hostname or ""
        if parts.port:
            host += f":{parts.port}"
        self.base_url = urlunsplit((parts.scheme, host, parts.path.rstrip("/"), "", ""))
        self.http = http or httpx.Client(timeout=DEFAULT_TIMEOUT)

    # ------------------------------------------------------------- setup
    @staticmethod
    def claim(setup_token: str, *, http: httpx.Client | None = None) -> str:
        """Exchange a one-time setup token for the access URL."""
        try:
            claim_url = base64.b64decode(setup_token.strip()).decode("utf-8").strip()
        except Exception as e:  # noqa: BLE001
            raise ConnectorError("setup token is not valid base64") from e
        if not claim_url.startswith("http"):
            raise ConnectorError("setup token did not decode to a claim URL")
        client = http or httpx.Client(timeout=DEFAULT_TIMEOUT)
        r = client.post(claim_url, content=b"", headers={"Content-Length": "0"})
        if r.status_code != 200:
            raise ConnectorError(f"claim failed: HTTP {r.status_code} {r.text[:200]}")
        access_url = r.text.strip()
        if "://" not in access_url:
            raise ConnectorError("claim did not return an access URL")
        return access_url

    # ------------------------------------------------------------ queries
    def accounts(
        self,
        *,
        start: dt.date | None = None,
        end: dt.date | None = None,
        pending: bool = True,
        balances_only: bool = False,
        account_ids: list[str] | None = None,
    ) -> dict[str, Any]:
        params: list[tuple[str, str]] = []
        if start:
            params.append(("start-date", str(_epoch(start))))
        if end:
            # end-date is exclusive: use the start of the day after
            params.append(("end-date", str(_epoch(end + dt.timedelta(days=1)))))
        if pending:
            params.append(("pending", "1"))
        if balances_only:
            params.append(("balances-only", "1"))
        for a in account_ids or []:
            params.append(("account", a))
        r = self.http.get(f"{self.base_url}/accounts", params=params, auth=self.auth)
        if r.status_code == 403:
            raise Forbidden(
                "SimpleFIN rejected the access URL (403): re-claim a new setup token, or the daily limit was hit"
            )
        if r.status_code == 429:
            raise RateLimited("SimpleFIN rate limit reached (429); try again tomorrow")
        if r.status_code != 200:
            raise ConnectorError(f"SimpleFIN HTTP {r.status_code}: {r.text[:200]}")
        try:
            return r.json()
        except ValueError as e:
            raise ConnectorError("SimpleFIN returned non-JSON") from e


def _epoch(d: dt.date) -> int:
    return int(dt.datetime(d.year, d.month, d.day, tzinfo=dt.UTC).timestamp())
