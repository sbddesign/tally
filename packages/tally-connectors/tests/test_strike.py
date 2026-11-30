import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from tally_connectors import get_connector_class
from tally_connectors.base import ConnectorError, Forbidden, RateLimited
from tally_connectors.strike.client import StrikeClient
from tally_connectors.strike.connector import StrikeConnector

FIXTURES = Path(__file__).with_name("fixtures")
ROUTES = {
    "/v1/balances": "strike_balances.json",
    "/v1/deposits": "strike_deposits.json",
    "/v1/payouts": "strike_payouts.json",
    "/v1/receive-requests/receives": "strike_receives.json",
    "/v1/invoices": "strike_invoices.json",
    "/v1/events": "strike_events.json",
    "/v1/payments/pay-1": "strike_payment.json",
    "/v1/currency-exchange-quotes/q-1": "strike_exchange_quote.json",
}


def _client(handler):
    transport = httpx.MockTransport(handler)  # no default client: sandboxes may lack CA certs
    return StrikeClient("sk-test-key", http=httpx.Client(transport=transport))


def _routed(calls: list | None = None):
    def handler(req: httpx.Request):
        if calls is not None:
            calls.append((req.url.path, dict(req.url.params.multi_items()), req.headers.get("authorization", "")))
        name = ROUTES.get(req.url.path)
        if name is None:
            return httpx.Response(404, text="not found")
        return httpx.Response(200, json=json.loads((FIXTURES / name).read_text()))

    return handler


def _connector(handler) -> StrikeConnector:
    return StrikeConnector("strike", "sk-test-key", client=_client(handler))


def test_balances_only_is_one_request_with_bearer_auth():
    calls = []
    snap = _connector(_routed(calls)).fetch(balances_only=True)
    assert [p for p, _, _ in calls] == ["/v1/balances"]
    assert calls[0][2] == "Bearer sk-test-key"
    assert snap.requests_used == 1
    by_cur = {a.currency: a for a in snap.accounts}
    assert set(by_cur) == {"USD", "BTC"}
    assert by_cur["USD"].id == "usd" and by_cur["USD"].name == "Cash (USD)"
    assert by_cur["BTC"].id == "btc" and by_cur["BTC"].name == "Bitcoin"
    assert by_cur["BTC"].balance == Decimal("0.05210001")  # satoshis survive
    assert by_cur["BTC"].available_balance == Decimal("0.05209501")
    assert by_cur["USD"].balance == Decimal("160.25")  # available + outgoing + reserved, not Strike's `total`
    assert all(a.institution == "Strike" for a in snap.accounts)


def test_full_fetch_assembles_history_from_all_sources():
    snap = _connector(_routed()).fetch()
    # balances + events + deposits + payouts + receives + invoices + 1 payment + 1 quote
    assert snap.requests_used == 8
    usd = next(a for a in snap.accounts if a.currency == "USD")
    btc = next(a for a in snap.accounts if a.currency == "BTC")

    by_id = {t.id: t for t in usd.transactions}
    assert by_id["deposit:dep-1"].amount == Decimal("500.00")
    assert by_id["deposit:dep-1"].posted == dt.date(2026, 8, 12)  # deposits carry no dates; dated by its event
    assert by_id["deposit:dep-2"].pending and by_id["deposit:dep-2"].amount == Decimal("100.00")
    # settled deposit with no date from any source: skipped with a warning, not mis-dated
    assert "deposit:dep-3" not in by_id
    assert len(snap.warnings) == 1 and snap.warnings[0].item_id == "dep-3"
    assert by_id["payout:po-1"].amount == Decimal("-201.50")  # amount + EXCLUSIVE fee (nested fee.feePolicy)
    assert by_id["invoice:inv-1"].amount == Decimal("25.00")
    assert by_id["invoice:inv-1"].posted == dt.date(2026, 8, 11)  # PAID event date, not issuance (2026-06-20)
    assert "invoice:inv-2" not in by_id  # UNPAID never posts
    assert by_id["exchange:q-1:src"].amount == Decimal("-100.99")  # source + fee
    assert by_id["exchange:q-1:src"].title == "Bought bitcoin"

    by_id = {t.id: t for t in btc.transactions}
    assert by_id["receive:rcv-1"].amount == Decimal("0.00021000")
    assert by_id["receive:rcv-1"].title == "Lightning receive"
    assert by_id["receive:rcv-2"].amount == Decimal("0.01000000")
    assert "txid f4184fc5" in by_id["receive:rcv-2"].memo
    assert by_id["payment:pay-1"].amount == Decimal("-0.00050120")  # totalAmount incl. fees
    assert by_id["payment:pay-1"].title == "Lightning payment"
    assert by_id["exchange:q-1:tgt"].amount == Decimal("0.00086500")
    # sorted by (posted, id) within each account
    assert [t.posted for t in btc.transactions] == sorted(t.posted for t in btc.transactions)


def test_payment_hydrated_once_despite_multiple_events():
    calls = []
    _connector(_routed(calls)).fetch()
    assert [p for p, _, _ in calls].count("/v1/payments/pay-1") == 1


def test_paged_follows_skip_until_short_page():
    pages = []

    def handler(req: httpx.Request):
        params = dict(req.url.params.multi_items())
        pages.append(params)
        skip = int(params["$skip"])
        n = 100 if skip == 0 else 50
        return httpx.Response(200, json={"items": [{"id": f"d-{skip + i}"} for i in range(n)], "count": 150})

    items = _client(handler).deposits()
    assert len(items) == 150
    assert [p["$skip"] for p in pages] == ["0", "100"]
    assert all(p["$top"] == "100" for p in pages)


def test_errors_map_to_exceptions():
    with pytest.raises(Forbidden):
        _client(lambda req: httpx.Response(401, text="no")).balances()
    with pytest.raises(RateLimited):
        _client(lambda req: httpx.Response(429, text="slow down", headers={"retry-after": "60"})).balances()


def test_missing_scope_aborts_instead_of_importing_partial_history():
    # A partial first sync would seed an opening balance that double-counts the
    # missing transactions once the scope is granted, so any 403 is fatal.
    def handler(req: httpx.Request):
        if req.url.path == "/v1/deposits":
            return httpx.Response(403, text="missing scope")
        return _routed()(req)

    with pytest.raises(Forbidden):
        _connector(handler).fetch()


def test_transient_hydration_failure_aborts_the_run():
    def handler(req: httpx.Request):
        if req.url.path == "/v1/payments/pay-1":
            return httpx.Response(500, text="oops")
        return _routed()(req)

    with pytest.raises(ConnectorError):
        _connector(handler).fetch()


def test_registry():
    assert get_connector_class("strike") is StrikeConnector


def test_pagination_continues_short_pages_until_known_total():
    skips = []

    def handler(req):
        skip = int(req.url.params["$skip"])
        skips.append(skip)
        return httpx.Response(200, json={"items": [{"id": f"p-{skip}"}], "count": 3, "isCountUnknown": False})

    assert [r["id"] for r in _client(handler).payouts()] == ["p-0", "p-1", "p-2"]
    assert skips == [0, 1, 2]


def test_unknown_count_is_ignored_and_short_page_ends_collection():
    def handler(req):
        skip = int(req.url.params["$skip"])
        batch = [{"id": f"p-{i}"} for i in range(100)] if skip == 0 else [{"id": "last"}]
        return httpx.Response(200, json={"items": batch, "count": -1, "isCountUnknown": True})

    assert len(_client(handler).payouts()) == 101


@pytest.mark.parametrize(
    "page",
    [
        None,
        [],
        {},
        {"items": None, "count": 0},
        {"items": [], "count": 1},
        {"items": [], "count": True},
        {"items": [], "count": -1},
        {"items": [], "count": 0, "isCountUnknown": "false"},
        {"items": [{"id": "x"}], "count": 0},
        {"items": [{}], "count": 1},
    ],
)
def test_malformed_or_incomplete_collection_is_fatal(page):
    with pytest.raises(ConnectorError):
        _client(lambda req: httpx.Response(200, json=page)).payouts()


@pytest.mark.parametrize("mode", ["repeated", "changing", "truncated"])
def test_pagination_refuses_repeated_ids_changing_counts_or_truncated_results(mode):
    def handler(req):
        skip = int(req.url.params["$skip"])
        items = [{"id": "first"}] if skip == 0 or mode == "repeated" else [{"id": "second"}]
        count = 3 if skip and mode == "changing" else 2
        if skip and mode == "truncated":
            items = []
        return httpx.Response(200, json={"items": items, "count": count})

    with pytest.raises(ConnectorError):
        _client(handler).payouts()


def test_empty_payouts_warn_about_coverage_without_claiming_retention():
    def handler(req):
        if req.url.path == "/v1/payouts":
            return httpx.Response(200, json={"items": [], "count": 0, "isCountUnknown": False})
        return _routed()(req)

    errors = [w.message for w in _connector(handler).fetch().warnings]
    assert any("no payouts" in warning and "coverage is unverified" in warning for warning in errors)
    assert not any("30 days" in warning for warning in errors)


def test_pagination_refuses_changed_count_availability():
    def handler(req):
        skip = int(req.url.params["$skip"])
        return httpx.Response(200, json={"items": [{"id": str(skip)}], "count": 3, "isCountUnknown": bool(skip)})

    with pytest.raises(ConnectorError, match="count availability changed"):
        _client(handler).payouts()
