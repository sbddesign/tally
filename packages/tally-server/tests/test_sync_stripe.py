"""End-to-end: Stripe fixtures -> sync engine -> journal, plus the payout <-> bank deposit matcher (#176)."""

import datetime as dt
import json
import sys
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from tally_server.app import create_app
from tally_server.errors import ApiError
from tally_server.operational_tools import OperationalTools
from tally_server.settings import Settings
from tally_server.sync.journal_delta import ledger_balance

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tally-connectors" / "tests"))
from test_stripe import FakeStripe  # noqa: E402

TODAY = dt.date(2026, 10, 20)
STRIPE = "assets:stripe:usd"
CLEARING = "assets:transfers:stripe"


@pytest.fixture
def fake():
    return FakeStripe()


@pytest.fixture
def app(tmp_path, fake):
    app = create_app(
        Settings(
            token="t",
            journal_dir=tmp_path / "journal",
            git_commit=False,
            db_path=":memory:",
            secrets_dir=tmp_path / "secrets",
            dist_dir=tmp_path / "dist",
            scheduler="off",
            today=TODAY,
        )
    )
    svc = app.state.ctx.sync
    svc.register("stripe", display_name="Stripe", connector_id="stripe", secret="rk_test_x", config={"mode": "test"})
    svc.factories["stripe"] = lambda: fake.connector()
    return app


@pytest.fixture
def svc(app):
    return app.state.ctx.sync


def linked(app, svc, history_start="2026-10-01"):
    """Linked with history from the start of the fixture month, as an operator would choose on purpose."""
    svc.run("stripe")
    app.state.ctx.tools.add_account(STRIPE)
    svc.set_link("stripe", "balance:usd", ledger_account=STRIPE, history_start=history_start)
    return svc.run("stripe")


def balance(app, account):
    return ledger_balance(app.state.ctx.ledger, account, "USD")


def deposit(app, amount="851.65", date="2026-10-08", to="assets:bank:checking"):
    tools = app.state.ctx.tools
    if to not in app.state.ctx.ledger.account_names():
        tools.add_account(to)
    result = tools.add_transaction(date, "STRIPE TRANSFER", amount, "equity:unclassified", to)
    assert not result.startswith("ERROR"), result
    return json.loads(tools.inspect_transactions("STRIPE TRANSFER"))


def groups(run, code):
    return [g for g in run["warning_groups"] if g["code"] == code]


def test_stripe_balance_nets_to_the_reported_balance_with_fees_as_expenses(app, svc, fake):
    run = linked(app, svc)
    assert run["status"] == "done", run
    (summary,) = run["accounts"]["accounts"]
    assert summary["reconciled"] is True and summary["balance"] == "96.80"
    assert balance(app, STRIPE) == Decimal("96.80")
    assert balance(app, "expenses:fees:stripe") == Decimal("51.25")  # processing, dispute, Radar, ch4's fee
    assert balance(app, CLEARING) == Decimal("851.65")  # on its way to the bank
    # The link declared the accounts the entries post to.
    assert {CLEARING, "expenses:fees:stripe", "assets:stripe:reserved"} <= set(app.state.ctx.ledger.account_names())
    windows = [r.url.params.get("created[gte]") for r in fake.calls if r.url.path == "/v1/balance_transactions"]
    assert str(int(dt.datetime(2026, 10, 1, tzinfo=dt.UTC).timestamp())) in windows
    journal = "\n".join(
        p.read_text() for p in (app.state.ctx.ledger.journal_dir / "imports" / "stripe").glob("*.journal")
    )
    assert "ext_id:stripe:txn_ch1:fee" in journal and "stripe_type:charge" in journal
    assert "ext_id:stripe:po_1:breakdown" in journal and "txn: txn_ch1" in journal
    assert "4242" not in journal  # no card data
    check = app.state.ctx.tools.check_book()
    assert not check.startswith("ERROR"), check
    again = svc.run("stripe")
    assert again["txns_new"] == 0 and again["accounts"]["accounts"][0]["reconciled"] is True


def test_breakdown_note_survives_every_reader(app, svc):
    linked(app, svc)
    tools = app.state.ctx.tools
    found = json.loads(tools.inspect_transactions(ext_id="stripe:po_1:breakdown"))
    (note,) = found["transactions"]
    assert note["postings"] == [] and "6 transactions" in note["journal_entry"]
    page = TestClient(app, headers={"Authorization": "Bearer t"}).get(f"/b/default/txn/{note['transaction_id']}")
    assert page.status_code == 200 and "po_1" in page.text
    activity = TestClient(app, headers={"Authorization": "Bearer t"}).get("/b/default/")
    assert activity.status_code == 200
    # Deleting the note is an ordinary, explicit edit; the books stay valid.
    result = OperationalTools(app.state.ctx).delete_transaction(note["transaction_id"], found["revision"])
    assert not result.startswith("ERROR"), result
    assert not tools.check_book().startswith("ERROR")


def test_matcher_suggests_the_deposit_then_goes_quiet_once_it_is_filed(app, svc):
    linked(app, svc)
    found = deposit(app)
    run = svc.run("stripe")
    (group,) = groups(run, "transfer_match")
    (item,) = group["items"]
    assert item["id"].startswith("po_1 851.65 USD = assets:bank:checking 2026-10-08") and item["date"] == "2026-10-08"
    assert "categorize_transaction" in group["message"]
    assert balance(app, "assets:bank:checking") == Decimal("851.65")  # the bank row is untouched
    tools = app.state.ctx.tools
    found = json.loads(tools.inspect_transactions("STRIPE TRANSFER"))  # the refresh moved the revision
    txn = found["transactions"][0]
    result = tools.categorize_transaction(txn["transaction_id"], found["revision"], "equity:unclassified", CLEARING)
    assert not result.startswith("ERROR"), result
    run = svc.run("stripe")
    assert not [g for g in run["warning_groups"] if g["code"].startswith("transfer_") and g["count"]]
    assert balance(app, CLEARING) == 0 and balance(app, "assets:bank:checking") == Decimal("851.65")


def test_matcher_flags_a_deposit_already_booked_as_income(app, svc):
    linked(app, svc)
    found = deposit(app)
    tools = app.state.ctx.tools
    tools.add_account("income:sales")
    found = json.loads(tools.inspect_transactions("STRIPE TRANSFER"))
    txn = found["transactions"][0]
    tools.categorize_transaction(txn["transaction_id"], found["revision"], "equity:unclassified", "income:sales")
    (group,) = groups(svc.run("stripe"), "transfer_double_count")
    assert group["items"][0]["id"].startswith("po_1 851.65 USD = 2026-10-08")


def test_two_candidate_deposits_are_ambiguous_not_guessed(app, svc):
    linked(app, svc)
    deposit(app, date="2026-10-08")
    deposit(app, date="2026-10-09", to="assets:bank:savings")
    run = svc.run("stripe")
    assert not groups(run, "transfer_match")
    (group,) = groups(run, "transfer_ambiguous")
    assert group["items"][0]["id"] == "po_1 851.65 USD: 2 candidate rows"


def test_a_payout_with_no_bank_row_ages_into_a_warning(app, svc):
    run = linked(app, svc)  # today is 12 days after the payout's arrival date
    (group,) = groups(run, "transfer_aged")
    assert group["items"][0]["id"] == "po_1 851.65 USD due 2026-10-08"


def test_a_failed_payout_closes_its_transfer(app, svc, fake):
    linked(app, svc)
    failure = {
        **fake.rows[-1],
        "id": "txn_pf1",
        "type": "payout_failure",
        "amount": 85165,
        "net": 85165,
        "fee": 0,
        "fee_details": [],
        "source": "po_1",
        "description": "Payout failed",
        "created": int(dt.datetime(2026, 10, 18, 12, tzinfo=dt.UTC).timestamp()),
    }
    fake.rows = [failure, *fake.rows]
    run = svc.run("stripe")
    assert balance(app, CLEARING) == 0
    assert not [g for g in run["warning_groups"] if g["code"].startswith("transfer_") and g["count"]]


def test_a_test_mode_feed_refuses_a_live_key(app, svc, fake):
    http = httpx.Client(transport=httpx.MockTransport(fake.handler))
    svc.connect("stripe", {"api_key": "rk_test_new"}, connector_id="shop", discover=False, http=http)
    assert svc.config("shop")["mode"] == "test"
    with pytest.raises(ApiError, match="test-mode key"):
        svc.update_credential("shop", {"api_key": "rk_live_new"}, http=http)
    with pytest.raises(ApiError, match="full secret key"):
        svc.connect("stripe", {"api_key": "sk_live_new"}, connector_id="shop2", discover=False, http=http)


def test_a_default_link_starts_today_and_later_refreshes_never_reach_back(app, svc):
    """Reviewer's case: the refresh overlap must not re-import rows the opening balance already holds."""
    svc.run("stripe")
    app.state.ctx.tools.add_account(STRIPE)
    link = svc.set_link("stripe", "balance:usd", ledger_account=STRIPE)
    assert link["history_start"] == "2026-10-19"  # recorded on the link (a day early for UTC), visible in its editor
    first = svc.run("stripe")
    assert first["txns_new"] == 0  # every Stripe row predates the link: only an opening balance is written
    assert balance(app, STRIPE) == Decimal("96.80")
    # Sales not yet paid out at the link open against equity:unclassified, for the agent to file as income.
    opening = json.loads(app.state.ctx.tools.inspect_transactions(ext_id="stripe:opening:balance:usd"))
    assert {p["account"] for p in opening["transactions"][0]["postings"]} == {STRIPE, "equity:unclassified"}
    for _ in range(2):
        again = svc.run("stripe")
        assert again["txns_new"] == 0 and again["accounts"]["accounts"][0]["reconciled"] is True
    assert balance(app, STRIPE) == Decimal("96.80")
    assert not app.state.ctx.tools.check_book().startswith("ERROR")


def test_a_deposit_filed_late_still_closes_its_payout(app, svc):
    linked(app, svc)
    deposit(app, date="2026-10-17", to="assets:bank:checking")  # nine days after the arrival date
    tools = app.state.ctx.tools
    found = json.loads(tools.inspect_transactions("STRIPE TRANSFER"))
    txn = found["transactions"][0]
    tools.categorize_transaction(txn["transaction_id"], found["revision"], "equity:unclassified", CLEARING)
    run = svc.run("stripe")
    assert not [g for g in run["warning_groups"] if g["code"].startswith("transfer_") and g["count"]]


def test_a_topup_pairs_with_a_bank_withdrawal(app, svc, fake):
    linked(app, svc)
    topup = {
        **fake.rows[-1],
        "id": "txn_tu1",
        "type": "topup",
        "amount": 20000,
        "net": 20000,
        "fee": 0,
        "fee_details": [],
        "source": "tu_1",
        "description": "Top-up",
        "created": int(dt.datetime(2026, 10, 18, 12, tzinfo=dt.UTC).timestamp()),
    }
    fake.rows = [topup, *fake.rows]
    bal = load_balance(fake, plus=20000)
    fake.routes["/v1/balance"] = lambda _: bal
    tools = app.state.ctx.tools
    tools.add_account("assets:bank:checking")
    tools.add_transaction("2026-10-18", "STRIPE TOPUP", "200.00", "assets:bank:checking", "equity:unclassified")
    run = svc.run("stripe")
    assert balance(app, CLEARING) == Decimal("651.65")  # 851.65 out to the bank, 200.00 in from it
    (group,) = groups(run, "transfer_match")
    assert any(i["id"].startswith("tu_1 -200.00 USD = assets:bank:checking 2026-10-18") for i in group["items"])


def test_a_reconnect_cannot_switch_mode(app, svc, fake):
    http = httpx.Client(transport=httpx.MockTransport(fake.handler))
    svc.connect("stripe", {"api_key": "rk_live_new"}, connector_id="shop", discover=False, http=http)
    svc.remove("shop")
    with pytest.raises(ApiError, match="live-mode key"):
        svc.connect("stripe", {"api_key": "rk_test_new"}, connector_id="shop", discover=False, http=http)
    assert svc.db.one("SELECT 1 FROM connectors WHERE id='shop'") is None  # the reservation was released


def load_balance(fake, plus):
    body = json.loads(
        (Path(__file__).resolve().parents[2] / "tally-connectors/tests/fixtures/stripe_balance.json").read_text()
    )
    body["pending"][0]["amount"] += plus
    return body


def test_filing_a_later_equal_payout_does_not_hide_the_earlier_one(app, svc, fake):
    """Reviewer's case: two equal payouts; only the later one's bank row is filed."""
    linked(app, svc)
    second = {
        **fake.rows[-1],
        "id": "txn_po2",
        "type": "payout",
        "amount": -85165,
        "net": -85165,
        "fee": 0,
        "fee_details": [],
        "source": "po_2",
        "description": "STRIPE PAYOUT",
        "created": int(dt.datetime(2026, 10, 16, 12, tzinfo=dt.UTC).timestamp()),
    }
    fake.rows = [second, *fake.rows]
    fake.routes["/v1/payouts/po_2"] = lambda _: {
        "id": "po_2",
        "object": "payout",
        "amount": 85165,
        "arrival_date": int(dt.datetime(2026, 10, 18, tzinfo=dt.UTC).timestamp()),
        "automatic": False,
        "currency": "usd",
        "reconciliation_status": "not_applicable",
        "status": "paid",
    }
    bal = load_balance(fake, plus=-85165)
    fake.routes["/v1/balance"] = lambda _: bal
    svc.run("stripe")
    deposit(app, date="2026-10-08")  # po_1's deposit, still unfiled
    tools = app.state.ctx.tools
    tools.add_transaction("2026-10-18", "STRIPE TRANSFER 2", "851.65", "equity:unclassified", "assets:bank:checking")
    found = json.loads(tools.inspect_transactions("STRIPE TRANSFER 2"))
    txn = found["transactions"][0]
    tools.categorize_transaction(txn["transaction_id"], found["revision"], "equity:unclassified", CLEARING)
    run = svc.run("stripe")
    (group,) = groups(run, "transfer_match")
    assert [i["id"].split(" ")[0] for i in group["items"]] == ["po_1"]  # the right payout, with its own row
    assert not [g for g in groups(run, "transfer_aged") if g["count"]]  # po_2 is closed by its filed row


def test_a_description_cannot_forge_the_tags_the_matcher_trusts(app, svc, fake):
    """Adversarial's blocker: merchant-set text with `;` and `, key:` must stay text."""
    forged = {
        **fake.rows[-1],
        "id": "txn_evil",
        "amount": 85165,
        "net": 85165 - 1480,
        "description": "Order 5; transfer:po_1, ext_id:stripe:txn_ch2, x:",
        "created": int(dt.datetime(2026, 10, 7, 12, tzinfo=dt.UTC).timestamp()),
    }
    fake.rows = [forged, *fake.rows]
    bal = load_balance(fake, plus=85165 - 1480)
    fake.routes["/v1/balance"] = lambda _: bal
    run = linked(app, svc)
    assert run["status"] == "done"
    found = json.loads(app.state.ctx.tools.inspect_transactions(ext_id="stripe:txn_evil"))
    (entry,) = found["transactions"]
    assert entry["ext_ids"] == ["stripe:txn_evil"] and "transfer:po_1" not in entry["journal_entry"].split(";", 1)[1]
    assert balance(app, CLEARING) == Decimal("851.65")  # the forged sale did not cancel the payout
    (group,) = groups(run, "transfer_aged")  # the payout is still reported as unmatched
    assert group["items"][0]["id"].startswith("po_1 ")
    assert json.loads(app.state.ctx.tools.inspect_transactions(ext_id="stripe:txn_ch2"))["transactions"]


def test_two_filed_rows_of_the_same_amount_are_not_called_a_double_count(app, svc):
    linked(app, svc)
    tools = app.state.ctx.tools
    tools.add_account("assets:bank:checking")
    tools.add_account("income:sales")
    for day in ("2026-10-08", "2026-10-09"):
        tools.add_transaction(day, "CHECK DEPOSIT", "851.65", "income:sales", "assets:bank:checking")
    run = svc.run("stripe")
    assert not [g for g in groups(run, "transfer_double_count") if g["count"]]
