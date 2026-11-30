"""Minimal Strike API client (https://docs.strike.me/api/).

Auth is a dashboard-issued API key sent as a bearer token; the key is the
connector secret. Collection endpoints return ``{"items": [...], "count": n}``
pages addressed with ``$skip``/``$top``. There is no unified transactions
endpoint: history is assembled from deposits, payouts, receives and invoices,
plus the available events feed to discover payments and
currency-exchange quotes, which are then fetched one by one.
"""

from __future__ import annotations

from typing import Any

import httpx

from ..base import ConnectorError, Forbidden, RateLimited

DEFAULT_BASE_URL = "https://api.strike.me/v1"
DEFAULT_TIMEOUT = 60.0
PAGE_SIZE = 100  # documented maximum for $top


class StrikeClient:
    def __init__(self, api_key: str, *, base_url: str = DEFAULT_BASE_URL, http: httpx.Client | None = None):
        key = (api_key or "").strip()
        if not key:
            raise ConnectorError("Strike API key is empty")
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {key}"}
        self.http = http or httpx.Client(timeout=DEFAULT_TIMEOUT)
        self.requests = 0

    def get(self, path: str, params: list[tuple[str, str]] | None = None) -> Any:
        r = self.http.get(f"{self.base_url}{path}", params=params or [], headers=self.headers)
        self.requests += 1
        if r.status_code in (401, 403):
            raise Forbidden(
                f"Strike rejected the request to {path} ({r.status_code}): "
                "check that the API key is valid and has the required read scopes"
            )
        if r.status_code == 429:
            retry = r.headers.get("retry-after")
            raise RateLimited("Strike rate limit reached (429)" + (f"; retry after {retry}s" if retry else ""))
        if r.status_code != 200:
            raise ConnectorError(f"Strike HTTP {r.status_code} on {path}: {r.text[:200]}")
        try:
            return r.json()
        except ValueError as e:
            raise ConnectorError(f"Strike returned non-JSON on {path}") from e

    def paged(self, path: str, params: list[tuple[str, str]] | None = None) -> list[dict]:
        items: list[dict] = []
        seen = set()
        skip = 0
        expected_total = None
        count_was_unknown = None
        identity_key = {"/invoices": "invoiceId", "/receive-requests/receives": "receiveId"}.get(path, "id")
        for _ in range(10000):
            page = self.get(path, [*(params or []), ("$skip", str(skip)), ("$top", str(PAGE_SIZE))])
            if not isinstance(page, dict) or not isinstance(page.get("items"), list):
                raise ConnectorError(f"Strike malformed collection on {path}; refusing partial history")
            batch = page["items"]
            unknown = page.get("isCountUnknown", False)
            if type(unknown) is not bool or len(batch) > PAGE_SIZE:
                raise ConnectorError(f"Strike malformed page metadata on {path}; refusing partial history")
            if count_was_unknown is not None and unknown != count_was_unknown:
                raise ConnectorError(f"Strike count availability changed during pagination on {path}; retry the sync")
            count_was_unknown = unknown
            if not unknown:
                count = page.get("count")
                if type(count) is not int or count < 0:
                    raise ConnectorError(f"Strike invalid count on {path}; refusing partial history")
                if expected_total is not None and count != expected_total:
                    raise ConnectorError(f"Strike collection changed during pagination on {path}; retry the sync")
                expected_total = count
            for item in batch:
                identity = item.get(identity_key) if isinstance(item, dict) else None
                if not isinstance(identity, str) or not identity or identity in seen:
                    raise ConnectorError(f"Strike missing or repeated record ID on {path}; refusing partial history")
                seen.add(identity)
            items.extend(batch)
            if expected_total is not None:
                if len(items) > expected_total or (not batch and len(items) < expected_total):
                    raise ConnectorError(
                        f"Strike incomplete or inconsistent collection on {path}; refusing partial history"
                    )
                if len(items) == expected_total:
                    return items
            elif len(batch) < PAGE_SIZE:
                return items
            # A short page with a known larger count is not the end of history.
            skip += len(batch)
        raise ConnectorError(f"Strike pagination limit reached on {path}; refusing partial history")

    # ------------------------------------------------------------ endpoints
    def balances(self) -> list[dict]:
        return self.get("/balances")

    def deposits(self) -> list[dict]:
        return self.paged("/deposits")

    def payouts(self) -> list[dict]:
        return self.paged("/payouts")

    def receives(self) -> list[dict]:
        return self.paged("/receive-requests/receives")

    def invoices(self) -> list[dict]:
        return self.paged("/invoices")

    def events(self) -> list[dict]:
        return self.paged("/events")

    def payment(self, payment_id: str) -> dict:
        return self.get(f"/payments/{payment_id}")

    def exchange_quote(self, quote_id: str) -> dict:
        return self.get(f"/currency-exchange-quotes/{quote_id}")
