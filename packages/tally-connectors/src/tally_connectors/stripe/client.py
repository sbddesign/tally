"""Minimal read-only Stripe API client (https://docs.stripe.com/api).

Only restricted keys are accepted (`rk_live_…` / `rk_test_…`): tally never takes a full secret key, and it makes
GET requests only. The API version is pinned so recorded fixtures and production parse the same shapes. List
endpoints page with `starting_after`/`has_more`; anything inconsistent fails the fetch rather than returning partial
history (the Strike connector's rule, #124).
"""

from __future__ import annotations

import time
from collections.abc import Callable
from email.utils import parsedate_to_datetime
from typing import Any

import httpx

from ..base import ConnectorError, Forbidden, RateLimited

DEFAULT_BASE_URL = "https://api.stripe.com/v1"
API_VERSION = "2026-09-30.endive"
DEFAULT_TIMEOUT = 60.0
PAGE_SIZE = 100  # documented maximum for `limit`
MAX_RETRIES = 3  # per request, on 429 (rate limit or object lock), with exponential backoff
MAX_PAGES = 10000


def key_mode(key: str) -> str:
    """'live' or 'test' for a restricted key; anything else (a full secret key above all) is refused."""
    key = (key or "").strip()
    if key.startswith("rk_live_"):
        return "live"
    if key.startswith("rk_test_"):
        return "test"
    if key.startswith(("sk_live_", "sk_test_")):
        raise ConnectorError(
            "That is a full secret key. Create a restricted key (rk_…) with Read access to Balance and Payouts "
            "and nothing else; tally only reads."
        )
    raise ConnectorError("Paste a Stripe restricted API key (it starts with rk_live_ or rk_test_)")


class StripeClient:
    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = DEFAULT_BASE_URL,
        http: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        key = (api_key or "").strip()
        self.mode = key_mode(key)
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {key}", "Stripe-Version": API_VERSION}
        self.http = http or httpx.Client(timeout=DEFAULT_TIMEOUT)
        self.sleep = sleep
        self.requests = 0
        self.server_time: int | None = None  # Stripe's clock at the last response (its Date header), in seconds

    def get(self, path: str, params: list[tuple[str, str]] | None = None) -> Any:
        for attempt in range(MAX_RETRIES + 1):
            r = self.http.get(f"{self.base_url}{path}", params=params or [], headers=self.headers)
            self.requests += 1
            if r.status_code != 429:
                break
            if attempt == MAX_RETRIES:
                reason = r.headers.get("stripe-rate-limited-reason") or "lock or rate limit"
                raise RateLimited(f"Stripe kept refusing {path} with 429 ({reason}); retry the sync later")
            self.sleep(0.5 * 2**attempt)
        try:
            self.server_time = int(parsedate_to_datetime(r.headers["date"]).timestamp())
        except (KeyError, TypeError, ValueError):
            self.server_time = None
        message = _error_message(r)
        if r.status_code == 401:
            raise Forbidden(f"Stripe rejected the API key on {path}: {message}")
        if r.status_code == 403 or (r.status_code == 400 and "permission" in message.lower()):
            # Stripe names the missing permission in the message; pass it on verbatim.
            raise Forbidden(f"Stripe refused {path}: {message}")
        if r.status_code != 200:
            raise ConnectorError(f"Stripe HTTP {r.status_code} on {path}: {message}")
        try:
            return r.json()
        except ValueError as e:
            raise ConnectorError(f"Stripe returned non-JSON on {path}") from e

    def list(self, path: str, params: list[tuple[str, str]] | None = None) -> list[dict]:
        items: list[dict] = []
        seen: set[str] = set()
        cursor: str | None = None
        for _ in range(MAX_PAGES):
            page_params = [*(params or []), ("limit", str(PAGE_SIZE))]
            if cursor:
                page_params.append(("starting_after", cursor))
            page = self.get(path, page_params)
            if (
                not isinstance(page, dict)
                or page.get("object") != "list"
                or not isinstance(page.get("data"), list)
                or type(page.get("has_more")) is not bool
                or len(page["data"]) > PAGE_SIZE
            ):
                raise ConnectorError(f"Stripe malformed list on {path}; refusing partial history")
            for item in page["data"]:
                identity = item.get("id") if isinstance(item, dict) else None
                if not isinstance(identity, str) or not identity or identity in seen:
                    raise ConnectorError(f"Stripe missing or repeated record ID on {path}; refusing partial history")
                seen.add(identity)
            items.extend(page["data"])
            if not page["has_more"]:
                return items
            if not page["data"]:
                raise ConnectorError(
                    f"Stripe reported more results after an empty page on {path}; refusing partial history"
                )
            cursor = page["data"][-1]["id"]
        raise ConnectorError(f"Stripe pagination limit reached on {path}; refusing partial history")

    # ------------------------------------------------------------ endpoints
    def balance(self) -> dict:
        return self.get("/balance")

    def balance_transactions(self, created_gte: int | None = None) -> list[dict]:
        return self.list("/balance_transactions", [("created[gte]", str(created_gte))] if created_gte else [])

    def payout_transactions(self, payout_id: str) -> list[dict]:
        return self.list("/balance_transactions", [("payout", payout_id)])

    def payouts(self, created_gte: int | None = None) -> list[dict]:
        return self.list("/payouts", [("created[gte]", str(created_gte))] if created_gte else [])

    def payout(self, payout_id: str) -> dict:
        return self.get(f"/payouts/{payout_id}")


def _error_message(r: httpx.Response) -> str:
    try:
        error = r.json().get("error") or {}
        return str(error.get("message") or "").strip() or f"HTTP {r.status_code}"
    except (ValueError, AttributeError):
        return r.text[:200]
