"""OAuth and paged PayPal Transaction Search (recorded-fixture contract)."""

from __future__ import annotations

import datetime as dt
import logging
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from ..base import ConnectorError, Forbidden, RateLimited

LIVE = "https://api-m.paypal.com"
SANDBOX = "https://api-m.sandbox.paypal.com"
PAGE_SIZE = 500
MAX_PAGES = 10000
MAX_RETRIES = 3
RECORD_CAP = 10000
log = logging.getLogger("tally.paypal")


class RangeTooLarge(ConnectorError):
    """PayPal's search result cap requires a shorter time window."""


class PayPalClient:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        *,
        base_url: str = LIVE,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        if not client_id or not client_secret:
            raise ConnectorError("PayPal client ID and secret are required")
        self.client_id = client_id
        self.client_secret = client_secret
        self.base_url = base_url.rstrip("/")
        self.http = http or httpx.Client(timeout=60)
        self.sleep = sleep
        self.requests = 0
        self._token: str | None = None
        self._expires_at = 0.0

    def _access_token(self) -> str:
        if self._token and time.monotonic() < self._expires_at:
            return self._token
        try:
            response = self.http.post(
                f"{self.base_url}/v1/oauth2/token",
                auth=(self.client_id, self.client_secret),
                data={"grant_type": "client_credentials"},
                headers={"Accept": "application/json", "Accept-Language": "en_US"},
            )
        except httpx.HTTPError as e:
            raise ConnectorError(f"PayPal OAuth request failed: {e}") from e
        self.requests += 1
        if response.status_code in (401, 403):
            raise Forbidden("PayPal rejected the client ID or secret")
        if response.status_code != 200:
            raise ConnectorError(f"PayPal OAuth HTTP {response.status_code}: {_message(response)}")
        try:
            body = response.json()
        except ValueError as e:
            raise ConnectorError("PayPal OAuth returned non-JSON") from e
        token, seconds = body.get("access_token"), body.get("expires_in")
        if not isinstance(token, str) or not token or type(seconds) is not int or seconds <= 0:
            raise ConnectorError("PayPal OAuth returned no usable access token")
        self._token = token
        self._expires_at = time.monotonic() + max(0, seconds - 60)
        return token

    def get(self, path: str, params: dict[str, str] | None = None) -> dict[str, Any]:
        for attempt in range(MAX_RETRIES + 1):
            try:
                response = self.http.get(
                    f"{self.base_url}{path}",
                    params=params,
                    headers={"Authorization": f"Bearer {self._access_token()}", "Accept": "application/json"},
                )
            except httpx.HTTPError as e:
                raise ConnectorError(f"PayPal request to {path} failed: {e}") from e
            self.requests += 1
            if path == "/v1/reporting/transactions" and response.status_code != 200 and _record_cap(response):
                raise RangeTooLarge(f"PayPal search range exceeded its record cap: {_message(response)}")
            if response.status_code not in (429, 500, 502, 503, 504):
                break
            if attempt == MAX_RETRIES:
                raise RateLimited(f"PayPal kept refusing {path} ({response.status_code}); retry later")
            self.sleep(0.5 * 2**attempt)
        if response.status_code in (401, 403):
            raise Forbidden(f"PayPal refused {path}: {_message(response)}")
        if response.status_code != 200:
            raise ConnectorError(f"PayPal HTTP {response.status_code} on {path}: {_message(response)}")
        try:
            body = response.json()
        except ValueError as e:
            raise ConnectorError(f"PayPal returned non-JSON on {path}") from e
        if not isinstance(body, dict):
            raise ConnectorError(f"PayPal returned a malformed object on {path}")
        return body

    def balances(self, at: dt.datetime) -> dict[str, Any]:
        return self.get("/v1/reporting/balances", {"as_of_time": _timestamp(at)})

    def transactions(self, start: dt.datetime, end: dt.datetime) -> list[dict[str, Any]]:
        start, end = start.replace(microsecond=0), end.replace(microsecond=0)
        if not start < end or end - start > dt.timedelta(days=31):
            raise ConnectorError("PayPal Transaction Search range must be at most 31 days")
        items: list[dict[str, Any]] = []
        seen: set[str] = set()
        total: int | None = None
        pages: int | None = None
        for page in range(1, MAX_PAGES + 1):
            body = self.get(
                "/v1/reporting/transactions",
                {
                    "start_date": _timestamp(start),
                    "end_date": _timestamp(end),
                    "fields": "transaction_info",
                    "balance_affecting_records_only": "Y",
                    "page_size": str(PAGE_SIZE),
                    "page": str(page),
                },
            )
            if (
                _parse_time(body.get("start_date")) is None
                or _parse_time(body.get("end_date")) is None
                or _parse_time(body.get("last_refreshed_datetime")) is None
                or _parse_time(body["start_date"]) > start
                or _parse_time(body["end_date"]) < end
                or _parse_time(body["last_refreshed_datetime"]) < end
            ):
                raise ConnectorError("PayPal did not serve the full requested history window")
            rows = body.get("transaction_details", [])
            count, count_pages = body.get("total_items"), body.get("total_pages")
            if (
                not isinstance(rows, list)
                or len(rows) > PAGE_SIZE
                or type(count) is not int
                or type(count_pages) is not int
                or count < 0
                or count_pages < 0
                or body.get("page") != page
                or (total is not None and (count != total or count_pages != pages))
            ):
                raise ConnectorError("PayPal returned malformed or changing pagination; refusing partial history")
            total, pages = count, count_pages
            if count >= RECORD_CAP:
                raise RangeTooLarge("PayPal search range reached its 10,000-record cap")
            if count == 0 and count_pages == 0 and not rows and page == 1:
                return []
            for row in rows:
                info = row.get("transaction_info") if isinstance(row, dict) else None
                identity = info.get("transaction_id") if isinstance(info, dict) else None
                if not isinstance(identity, str) or not identity or identity in seen:
                    raise ConnectorError("PayPal returned a missing or duplicate balance-affecting ID")
                seen.add(identity)
            items.extend(rows)
            if len(items) > count or (not rows and len(items) < count):
                raise ConnectorError("PayPal returned an incomplete page; refusing partial history")
            if page == count_pages:
                if len(items) != count:
                    raise ConnectorError("PayPal page count does not match items; refusing partial history")
                return items
            if count_pages < page or len(items) == count:
                raise ConnectorError("PayPal page metadata changed; refusing partial history")
        raise ConnectorError("PayPal page limit reached; refusing partial history")


def _timestamp(value: dt.datetime) -> str:
    return value.astimezone(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _parse_time(value: Any) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        result = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        return result.astimezone(dt.UTC) if result.tzinfo else None
    except ValueError:
        return None


def _message(response: httpx.Response) -> str:
    try:
        body = response.json()
        return str(body.get("message") or body.get("error_description") or body.get("name") or "unknown error")[:200]
    except (ValueError, AttributeError):
        return response.text[:200]


def _record_cap(response: httpx.Response) -> bool:
    detail = response.text[:2000]
    matched = re.search(
        r"10,?000|(?:max(?:imum)?|limit|too many|exceed).{0,60}(?:record|transaction)|"
        r"(?:record|transaction).{0,60}(?:limit|exceed)",
        detail,
        re.I,
    )
    if matched:
        log.warning("PayPal search range cap matched response: %s", _message(response))
    return bool(matched)
