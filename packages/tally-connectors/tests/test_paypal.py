"""PayPal connector using saved response-shape fixtures; no live credentials."""

import copy
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from tally_connectors.base import ConnectorError, DateWindow, RateLimited
from tally_connectors.paypal.client import PayPalClient
from tally_connectors.paypal.connector import PayPalConnector

FIXTURES = Path(__file__).parent / "fixtures"
NOW = dt.datetime(2026, 10, 20, 23, tzinfo=dt.UTC)


def load(name):
    return json.loads((FIXTURES / name).read_text())


class FakePayPal:
    def __init__(self, rows=None):
        self.rows = rows if rows is not None else load("paypal_transactions.json")["transaction_details"]
        self.balances = load("paypal_balances.json")
        self.calls = []

    def handler(self, request):
        self.calls.append(request)
        if request.url.path == "/v1/oauth2/token":
            assert request.method == "POST"
            return httpx.Response(200, json={"access_token": "fixture-token", "expires_in": 3600})
        assert request.headers["authorization"] == "Bearer fixture-token"
        if request.url.path == "/v1/reporting/balances":
            return httpx.Response(200, json=self.balances)
        if request.url.path == "/v1/reporting/transactions":
            assert request.url.params["balance_affecting_records_only"] == "Y"
            assert request.url.params["page_size"] == "500"
            start = dt.datetime.fromisoformat(request.url.params["start_date"].replace("Z", "+00:00"))
            end = dt.datetime.fromisoformat(request.url.params["end_date"].replace("Z", "+00:00"))
            assert end - start <= dt.timedelta(days=31)
            rows = [
                row
                for row in self.rows
                if start
                <= dt.datetime.fromisoformat(
                    row["transaction_info"]["transaction_initiation_date"].replace("Z", "+00:00")
                )
                <= end
            ]
            return httpx.Response(
                200,
                json={
                    "page": 1,
                    "total_pages": 1,
                    "total_items": len(rows),
                    "transaction_details": rows,
                    "start_date": request.url.params["start_date"],
                    "end_date": request.url.params["end_date"],
                    "last_refreshed_datetime": request.url.params["end_date"],
                },
            )
        return httpx.Response(404, json={"message": "unknown fixture route"})

    def client(self):
        return PayPalClient(
            "synthetic-client", "synthetic-secret", http=httpx.Client(transport=httpx.MockTransport(self.handler))
        )

    def connector(self):
        return PayPalConnector(
            "paypal-shop",
            "synthetic-secret",
            {"client_id": "synthetic-client", "mode": "sandbox"},
            client=self.client(),
            now=NOW,
        )


def test_fixture_reconciles_each_currency_and_preserves_gross_fee_and_fx():
    fake = FakePayPal()
    snap = fake.connector().fetch(DateWindow(start=dt.date(2026, 10, 1), end=dt.date(2026, 10, 20)))
    accounts = {a.currency: a for a in snap.accounts}
    assert {c: a.balance for c, a in accounts.items()} == {"USD": Decimal("18.21"), "EUR": Decimal("52.00")}
    assert {c: sum(t.amount for t in a.transactions) for c, a in accounts.items()} == {
        "USD": Decimal("18.21"),
        "EUR": Decimal("52.00"),
    }
    usd = {t.id: t for t in accounts["USD"].transactions}
    assert usd["PAYPALUSD00000001"].amount == Decimal("100.00")
    assert usd["PAYPALUSD00000001:fee"].amount == Decimal("-13.79")
    assert ";" not in usd["PAYPALUSD00000001"].payee
    assert usd["PAYPALUSD00000002"].amount == Decimal("-20.00")
    assert usd["PAYPALUSD00000002:fee"].amount == Decimal("2.00")
    assert usd["PAYPALUSD00000002:fee"].postings[1].amount == Decimal("-2.00")
    assert usd["PAYPALFXUSD000001"].postings[1].account == "equity:conversion:paypal:paypal-shop"
    eur = {t.id: t for t in accounts["EUR"].transactions}
    assert eur["PAYPALFXEUR000001"].amount == Decimal("-45.00")
    assert eur["PAYPALFEEEUR00001"].postings[1].account == "expenses:fees:paypal"
    withdrawal = usd["PAYPALBANK0000001"]
    assert withdrawal.postings[1].account == "assets:transfers:paypal-shop"
    assert withdrawal.tags["transfer_expected"] == "2026-10-08"
    assert snap.requests_used == 3  # token, balances, one transaction page


def test_missing_conversion_leg_waits_then_fails_after_grace():
    rows = load("paypal_transactions.json")["transaction_details"]
    rows = [r for r in rows if r["transaction_info"]["transaction_id"] != "PAYPALFXUSD000001"]
    snap = FakePayPal(rows).connector().fetch(DateWindow(start=dt.date(2026, 10, 1), end=dt.date(2026, 10, 20)))
    assert [w.code for w in snap.warnings] == ["paypal_conversion_pending"]
    assert "PAYPALFXEUR000001" not in [t.id for a in snap.accounts for t in a.transactions]
    stale = copy.deepcopy(rows)
    for r in stale:
        if r["transaction_info"]["transaction_id"] == "PAYPALFXEUR000001":
            r["transaction_info"]["transaction_initiation_date"] = "2026-09-01T12:05:00Z"
    with pytest.raises(ConnectorError, match="lacks its other currency leg"):
        FakePayPal(stale).connector().fetch(DateWindow(start=dt.date(2026, 9, 1), end=dt.date(2026, 10, 20)))


def test_duplicate_id_and_incomplete_page_fail_closed():
    fake = FakePayPal()
    client = fake.client()
    start = dt.datetime(2026, 10, 1, tzinfo=dt.UTC)
    end = dt.datetime(2026, 10, 20, tzinfo=dt.UTC)
    fake.rows = [*fake.rows, copy.deepcopy(fake.rows[0])]
    with pytest.raises(ConnectorError, match="duplicate balance-affecting ID"):
        client.transactions(start, end)

    def short_page(request):
        if request.url.path.endswith("token"):
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        return httpx.Response(
            200,
            json={
                "page": 1,
                "total_pages": 2,
                "total_items": 3,
                "transaction_details": [],
                "start_date": request.url.params["start_date"],
                "end_date": request.url.params["end_date"],
                "last_refreshed_datetime": request.url.params["end_date"],
            },
        )

    client = PayPalClient("id", "secret", http=httpx.Client(transport=httpx.MockTransport(short_page)))
    with pytest.raises(ConnectorError, match="incomplete page"):
        client.transactions(start, end)


def test_reporting_response_must_cover_requested_window():
    def stale_page(request):
        if request.url.path.endswith("token"):
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        return httpx.Response(
            200,
            json={
                "page": 1,
                "total_pages": 0,
                "total_items": 0,
                "transaction_details": [],
                "start_date": request.url.params["start_date"],
                "end_date": request.url.params["end_date"],
                "last_refreshed_datetime": "2026-10-02T00:00:00Z",
            },
        )

    client = PayPalClient("id", "secret", http=httpx.Client(transport=httpx.MockTransport(stale_page)))
    with pytest.raises(ConnectorError, match="full requested history window"):
        client.transactions(dt.datetime(2026, 10, 1, tzinfo=dt.UTC), dt.datetime(2026, 10, 3, tzinfo=dt.UTC))


def test_retry_exhaustion_and_three_year_boundary():
    responses = 0

    def rate_limited(request):
        nonlocal responses
        responses += 1
        if request.url.path.endswith("token"):
            return httpx.Response(200, json={"access_token": "t", "expires_in": 3600})
        return httpx.Response(429, json={"message": "rate limited"})

    client = PayPalClient(
        "id", "secret", http=httpx.Client(transport=httpx.MockTransport(rate_limited)), sleep=lambda _: None
    )
    with pytest.raises(RateLimited):
        client.balances(NOW)
    assert responses == 5
    with pytest.raises(ConnectorError, match="previous three years"):
        FakePayPal().connector().fetch(DateWindow(start=dt.date(2020, 1, 1), end=NOW.date()))


def test_schema_length_ids_and_adaptive_record_cap():
    fake = FakePayPal()
    fake.rows[0]["transaction_info"]["transaction_id"] = "PAYPAL_ID_WITH_UNDERSCORE_1"[:24]
    fake.rows[3]["transaction_info"]["paypal_reference_id"] = "REFERENCE-ID_WITH_HYPHEN"[:24]
    fake.rows[4]["transaction_info"]["paypal_reference_id"] = "REFERENCE-ID_WITH_HYPHEN"[:24]
    split_calls = 0

    def capped(request):
        nonlocal split_calls
        if request.url.path == "/v1/reporting/transactions":
            start = dt.datetime.fromisoformat(request.url.params["start_date"].replace("Z", "+00:00"))
            end = dt.datetime.fromisoformat(request.url.params["end_date"].replace("Z", "+00:00"))
            if end - start > dt.timedelta(days=5):
                split_calls += 1
                return httpx.Response(400, json={"message": "Search exceeds 10,000 transactions"})
        return fake.handler(request)

    client = PayPalClient("id", "secret", http=httpx.Client(transport=httpx.MockTransport(capped)))
    connector = PayPalConnector("paypal-shop", "secret", {"client_id": "id", "mode": "sandbox"}, client=client, now=NOW)
    snap = connector.fetch(DateWindow(start=dt.date(2026, 10, 1), end=dt.date(2026, 10, 20)))
    assert split_calls > 0
    assert {a.currency: sum(t.amount for t in a.transactions) for a in snap.accounts} == {
        "USD": Decimal("18.21"),
        "EUR": Decimal("52.00"),
    }


def test_total_items_at_record_cap_retries_with_shorter_range():
    fake = FakePayPal()
    original = fake.handler

    def capped_count(request):
        if request.url.path == "/v1/reporting/transactions":
            start = dt.datetime.fromisoformat(request.url.params["start_date"].replace("Z", "+00:00"))
            end = dt.datetime.fromisoformat(request.url.params["end_date"].replace("Z", "+00:00"))
            if end - start > dt.timedelta(days=5):
                body = original(request).json()
                body["total_items"] = 10000
                return httpx.Response(200, json=body)
        return original(request)

    client = PayPalClient("id", "secret", http=httpx.Client(transport=httpx.MockTransport(capped_count)))
    connector = PayPalConnector("paypal-shop", "secret", {"client_id": "id", "mode": "sandbox"}, client=client, now=NOW)
    assert connector.fetch(DateWindow(start=dt.date(2026, 10, 1), end=dt.date(2026, 10, 20))).accounts


def test_setup_uses_both_reporting_scopes_and_stores_secret_only():
    fake = FakePayPal()
    values = {"client_id": "synthetic-client", "client_secret": "synthetic-secret", "environment": "sandbox"}
    secret, config = PayPalConnector.prepare_setup(
        values, http=httpx.Client(transport=httpx.MockTransport(fake.handler))
    )
    assert secret == "synthetic-secret" and config == {"client_id": "synthetic-client", "mode": "sandbox"}
    assert [r.url.path for r in fake.calls] == [
        "/v1/oauth2/token",
        "/v1/reporting/balances",
        "/v1/reporting/transactions",
    ]
