"""Stripe connector against recorded-shape fixtures: payout contents, exact fees, and fail-closed history."""

import copy
import datetime as dt
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from tally_connectors.base import ConnectorError, DateWindow, Forbidden, RateLimited
from tally_connectors.stripe.client import API_VERSION, StripeClient, key_mode
from tally_connectors.stripe.connector import TYPES, UNSUPPORTED, StripeConnector, minor_to_decimal

FIXTURES = Path(__file__).parent / "fixtures"
KEY = "rk_test_synthetic"


def load(name):
    return json.loads((FIXTURES / name).read_text())


class FakeStripe:
    def __init__(self, rows=None):
        self.calls: list[httpx.Request] = []
        self.rows = rows if rows is not None else load("stripe_balance_transactions.json")["data"]
        self.routes = {
            "/v1/balance": lambda r: load("stripe_balance.json"),
            "/v1/payouts": lambda r: load("stripe_payouts.json"),
        }

    server_time = "Tue, 20 Oct 2026 23:00:00 GMT"  # Stripe's clock in the fixtures' world

    def handler(self, req: httpx.Request) -> httpx.Response:
        response = self._respond(req)
        response.headers["date"] = self.server_time
        return response

    def _respond(self, req: httpx.Request) -> httpx.Response:
        self.calls.append(req)
        assert req.headers["Stripe-Version"] == API_VERSION and req.method == "GET"
        if req.url.path == "/v1/balance_transactions":
            if req.url.params.get("payout") == "po_1":
                return httpx.Response(200, json=load("stripe_payout_po_1_transactions.json"))
            since = int(req.url.params.get("created[gte]", 0))
            rows = [r for r in self.rows if type(r.get("created")) is not int or r["created"] >= since]
            return httpx.Response(200, json={"object": "list", "data": rows, "has_more": False})
        route = self.routes.get(req.url.path)
        if route is None:
            return httpx.Response(404, json={"error": {"message": f"No such route {req.url.path}"}})
        body = route(req)
        return body if isinstance(body, httpx.Response) else httpx.Response(200, json=body)

    def client(self, key=KEY):
        return StripeClient(key, http=httpx.Client(transport=httpx.MockTransport(self.handler)), sleep=lambda _: None)

    def connector(self, config=None):
        return StripeConnector("stripe", KEY, config or {"mode": "test"}, client=self.client())


def by_id(snapshot):
    (acct,) = snapshot.accounts
    return acct, {t.id: t for t in acct.transactions}


def test_payout_breaks_down_into_charges_refunds_disputes_and_fees():
    fake = FakeStripe()
    acct, txns = by_id(fake.connector().fetch(DateWindow(start=dt.date(2026, 10, 1), end=dt.date(2026, 10, 20))))
    assert acct.id == "balance:usd" and acct.currency == "USD" and acct.balance == Decimal("96.80")
    # Every entry sums to the reported balance: available + pending.
    assert sum(t.amount for t in txns.values()) == acct.balance
    charge = txns["txn_ch1"]
    assert charge.amount == Decimal("500.00") and charge.postings == [] and charge.payee == "Invoice 1001 Acme Co"
    fee = txns["txn_ch1:fee"]
    assert fee.amount == Decimal("-14.80") and [(p.account, p.amount) for p in fee.postings] == [
        ("stripe:balance", Decimal("-14.80")),
        ("expenses:fees:stripe", Decimal("14.80")),
    ]
    assert txns["txn_dp1"].amount == Decimal("-100.00") and txns["txn_dp1:fee"].memo == "Dispute fee"
    assert txns["txn_re1"].amount == Decimal("-50.00") and "txn_re1:fee" not in txns
    radar = txns["txn_rf1"]
    assert radar.postings[1].account == "expenses:fees:stripe" and radar.amount == Decimal("-2.00")
    payout = txns["txn_po1"]
    assert payout.amount == Decimal("-851.65")
    assert [(p.account, p.amount) for p in payout.postings][1] == ("assets:transfers:stripe", Decimal("851.65"))
    assert payout.tags == {
        "stripe_type": "payout",
        "stripe_source": "po_1",
        "transfer": "po_1",
        "transfer_expected": "2026-10-08",
    }
    assert txns["txn_ch4:fee"].amount == Decimal("-2.90") and txns["txn_ch4:fee:tax"].amount == Decimal("-0.30")
    assert txns["txn_ch4:fee:tax"].postings == []  # tax on fees goes to equity:unclassified for the agent
    note = txns["po_1:breakdown"]
    assert note.memo_only and note.amount == 0 and note.posted == dt.date(2026, 10, 8)
    assert note.tags == {"payout": "po_1"}
    assert note.comments == [f"txn: {i}" for i in ("txn_rf1", "txn_dp1", "txn_re1", "txn_ch3", "txn_ch2", "txn_ch1")]
    assert (
        "6 transactions" in note.memo
        and "payments 1050.00, refunds -50.00, disputes and adjustments -100.00, Stripe service fees -2.00; fees 46.35 USD"
        in note.memo
    )
    windowed = [r for r in fake.calls if r.url.path == "/v1/balance_transactions" and "payout" not in r.url.params]
    assert windowed[0].url.params["created[gte]"] == str(int(dt.datetime(2026, 10, 1, tzinfo=dt.UTC).timestamp()))


def test_balances_only_reads_just_the_balance():
    fake = FakeStripe()
    snap = fake.connector().fetch(balances_only=True)
    assert [r.url.path for r in fake.calls] == ["/v1/balance"]
    assert snap.accounts[0].transactions == []


def test_manual_and_unreconciled_payouts_get_no_breakdown():
    fake = FakeStripe()
    payout = load("stripe_payouts.json")
    payout["data"][0]["automatic"] = False
    payout["data"][0]["reconciliation_status"] = "not_applicable"
    fake.routes["/v1/payouts"] = lambda r: payout
    _, txns = by_id(fake.connector().fetch())
    assert "po_1:breakdown" not in txns and txns["txn_po1"].tags["transfer_expected"] == "2026-10-08"


def test_topups_and_payout_failures_share_the_transfer():
    rows = [
        _row("txn_t1", "topup", 20000, "tu_1"),
        _row("txn_pf", "payout_failure", 85165, "po_1"),
    ]
    _, txns = by_id(FakeStripe(rows).connector().fetch())
    topup = txns["txn_t1"]
    assert topup.amount == Decimal("200.00") and topup.postings[1].amount == Decimal("-200.00")
    assert topup.tags["transfer"] == "tu_1" and topup.tags["transfer_expected"] == "2026-10-10"
    failure = txns["txn_pf"]
    assert failure.tags["transfer"] == "po_1" and "transfer_expected" not in failure.tags
    assert failure.postings[1].amount == Decimal("-851.65")  # takes the payout back out of clearing


def test_every_documented_type_is_classified():
    documented = """tax_fund adjustment advance advance_funding anticipation_repayment application_fee
    application_fee_refund charge climate_order_purchase climate_order_refund connect_collection_transfer contribution
    inbound_transfer inbound_transfer_reversal issuing_authorization_hold issuing_authorization_release issuing_dispute
    issuing_dispute_provisional_credit issuing_dispute_provisional_credit_reversal issuing_transaction
    obligation_outbound obligation_reversal_inbound payment payment_failure_refund payment_network_reserve_hold
    payment_network_reserve_release payment_refund payment_reversal payment_unreconciled payout payout_cancel
    payout_failure payout_minimum_balance_hold payout_minimum_balance_release refund refund_failure reserve_transaction
    reserved_funds reserve_hold reserve_release stripe_fee stripe_fx_fee stripe_balance_payment_debit
    stripe_balance_payment_debit_reversal tax_fee topup topup_reversal transfer transfer_cancel transfer_failure
    transfer_refund fee_credit_funding""".split()
    assert len(documented) == 52 and set(documented) == set(TYPES)


@pytest.mark.parametrize("kind", ["transfer", "issuing_transaction", "application_fee", "brand_new_type"])
def test_unsupported_and_unknown_types_fail_closed(kind):
    assert TYPES.get(kind) in (UNSUPPORTED, None)
    with pytest.raises(ConnectorError, match="refusing"):
        FakeStripe([_row("txn_x", kind, 1000, None)]).connector().fetch()


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda r: r.update(amount=10.5), "not an integer"),
        (lambda r: r.update(amount=True), "not an integer"),
        (lambda r: r.update(net=r["net"] + 1), "net != amount - fee"),
        (lambda r: r.update(fee=100, net=r["amount"] - 100, fee_details=[]), "without fee_details"),
        (lambda r: r["fee_details"].append({"amount": 1, "currency": "usd", "type": "stripe_fee"}), "add up"),
        (lambda r: r["fee_details"].append({"amount": 0, "currency": "usd", "type": "application_fee"}), "fee type"),
        (lambda r: r.update(currency=None), "currency"),
        (lambda r: r.update(created="yesterday"), "timestamp"),
        (lambda r: r.update(id="ch_1"), "txn_ id"),
    ],
)
def test_malformed_rows_fail_closed(mutate, message):
    row = copy.deepcopy(load("stripe_balance_transactions.json")["data"][-1])  # txn_ch1 with a processing fee
    mutate(row)
    with pytest.raises(ConnectorError, match=message):
        FakeStripe([row]).connector().fetch()


def test_other_balances_are_reported_not_imported():
    row = _row("txn_i1", "issuing_transaction", -500, None)
    row["balance_type"] = "issuing"
    snap = FakeStripe([row]).connector().fetch()
    assert [t.id for t in snap.accounts[0].transactions] == ["po_1:breakdown"]  # a recent payout's note only
    (warning,) = snap.warnings
    assert warning.code == "stripe_other_balance" and warning.item_id == "txn_i1"


def test_pagination_follows_cursors_and_refuses_gaps():
    rows = load("stripe_balance_transactions.json")["data"]
    pages = {None: (rows[:4], True), rows[3]["id"]: (rows[4:], False)}
    fake = FakeStripe()

    def handler(req):
        cursor = req.url.params.get("starting_after")
        data, more = pages[cursor]
        assert req.url.params["limit"] == "100"
        return httpx.Response(200, json={"object": "list", "data": data, "has_more": more})

    client = StripeClient(KEY, http=httpx.Client(transport=httpx.MockTransport(handler)))
    assert [r["id"] for r in client.list("/balance_transactions")] == [r["id"] for r in rows]
    assert client.requests == 2
    for broken in ({None: ([], True)}, {None: (rows[:2], True), rows[1]["id"]: (rows[1:3], False)}):
        pages = broken
        with pytest.raises(ConnectorError, match="refusing partial history"):
            client.list("/balance_transactions")
    pages = {None: ({"oops": 1}, False)}
    with pytest.raises(ConnectorError, match="malformed"):
        client.list("/balance_transactions")
    assert fake.rows  # the fixture is untouched


def test_rate_limits_retry_with_backoff_then_give_up():
    responses = [httpx.Response(429, headers={"Stripe-Rate-Limited-Reason": "endpoint-rate"})] * 2 + [
        httpx.Response(200, json=load("stripe_balance.json"))
    ]
    slept = []
    client = StripeClient(
        KEY, http=httpx.Client(transport=httpx.MockTransport(lambda r: responses.pop(0))), sleep=slept.append
    )
    assert client.balance()["object"] == "balance" and slept == [0.5, 1.0] and client.requests == 3
    client = StripeClient(
        KEY,
        http=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(429))),
        sleep=lambda _: None,
    )
    with pytest.raises(RateLimited, match="retry the sync later"):
        client.balance()
    assert client.requests == 4


def test_missing_permission_is_named_from_stripes_message():
    msg = "The provided key 'rk_test_***' does not have the required permissions for this endpoint: rak_payout_read."
    client = StripeClient(
        KEY,
        http=httpx.Client(
            transport=httpx.MockTransport(lambda r: httpx.Response(403, json={"error": {"message": msg}}))
        ),
    )
    with pytest.raises(Forbidden, match="rak_payout_read"):
        client.payouts()


def test_only_restricted_keys_are_accepted():
    assert key_mode("rk_live_x") == "live" and key_mode(" rk_test_x ") == "test"
    for key in ("sk_live_x", "sk_test_x"):
        with pytest.raises(ConnectorError, match="full secret key"):
            key_mode(key)
    with pytest.raises(ConnectorError, match="restricted API key"):
        key_mode("pk_live_x")


def test_setup_checks_the_key_and_records_its_mode():
    fake = FakeStripe()
    http = httpx.Client(transport=httpx.MockTransport(fake.handler))
    assert StripeConnector.prepare_setup({"api_key": "rk_live_abc"}, http=http) == ("rk_live_abc", {"mode": "live"})
    with pytest.raises(ConnectorError, match="full secret key"):
        StripeConnector.prepare_setup({"api_key": "sk_live_abc"}, http=http)
    assert fake.calls and all("sk_live" not in str(r.headers) for r in fake.calls)
    with pytest.raises(ConnectorError, match="test-mode feed"):
        StripeConnector("stripe", "rk_live_abc", {"mode": "test"}, client=FakeStripe().client("rk_live_abc"))


def test_required_accounts_follow_config():
    assert StripeConnector.required_accounts({}) == [
        "assets:transfers:stripe",
        "expenses:fees:stripe",
        "assets:stripe:reserved",
    ]
    assert StripeConnector.required_accounts({"fee_account": "expenses:bank-fees"})[1] == "expenses:bank-fees"


def test_minor_units_are_exact_per_currency():
    assert minor_to_decimal(123456789, "usd", "x") == Decimal("1234567.89")
    assert minor_to_decimal(500, "jpy", "x") == Decimal("500")
    assert minor_to_decimal(1234, "kwd", "x") == Decimal("1.234")
    assert minor_to_decimal(-1, "eur", "x") == Decimal("-0.01")


def _row(tid, kind, amount, source, day=10):
    created = int(dt.datetime(2026, 10, day, 12, tzinfo=dt.UTC).timestamp())
    return {
        "id": tid,
        "object": "balance_transaction",
        "amount": amount,
        "balance_type": "payments",
        "created": created,
        "currency": "usd",
        "description": None,
        "fee": 0,
        "fee_details": [],
        "net": amount,
        "source": source,
        "status": "available",
        "type": kind,
    }


def test_rows_newer_than_the_balance_wait_for_the_next_refresh():
    """A sale landing mid-read would be in the history but not the balance. An unchanged balance before and after
    the list proves every listed row is in it; an account that keeps moving falls back to Stripe's own clock."""
    fake = FakeStripe()
    calls = []

    def moving(_):
        calls.append(1)
        body = load("stripe_balance.json")
        body["pending"][0]["amount"] += len(calls)  # changes on every read
        return body

    fake.routes["/v1/balance"] = moving
    fake.server_time = "Mon, 05 Oct 2026 23:00:00 GMT"  # before Oct 6's payout
    acct, txns = by_id(fake.connector().fetch())
    assert len(calls) == 6  # three before-and-after pairs, all moving
    assert "txn_po1" not in txns and "txn_ch4" not in txns and "txn_dp1" in txns
    steady = FakeStripe()
    steady.server_time = "Mon, 05 Oct 2026 23:00:00 GMT"
    _, txns = by_id(steady.connector().fetch())
    assert "txn_po1" in txns  # the balance did not move during the list, so every row is in it


def test_a_breakdown_that_does_not_add_up_is_not_written():
    fake = FakeStripe()
    listing = load("stripe_payout_po_1_transactions.json")
    listing["data"] = [r for r in listing["data"] if r["id"] != "txn_rf1"]  # Stripe returned a short list
    original = fake._respond

    def short(req):
        if req.url.params.get("payout") == "po_1":
            fake.calls.append(req)
            return httpx.Response(200, json=listing)
        return original(req)

    fake._respond = short
    snap = fake.connector().fetch()
    _, txns = by_id(snap)
    assert "po_1:breakdown" not in txns and "txn_po1" in txns
    (warning,) = [w for w in snap.warnings if w.code == "stripe_breakdown_mismatch"]
    assert warning.item_id == "po_1: its rows do not add up to the payout amount"


def test_ugx_is_refused_until_confirmed():
    with pytest.raises(ConnectorError, match="UGX"):
        minor_to_decimal(100, "ugx", "x")
