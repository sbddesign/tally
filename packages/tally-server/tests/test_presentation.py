"""Financial presentation: revenues roots, splits, refunds, native commodities, period drill-downs, provenance."""

import datetime as dt

import pytest
from fastapi.testclient import TestClient
from tally_server.app import create_app
from tally_server.settings import Settings
from test_ui import TOKEN, _make_app, _poll_until_done

MINUS = "−"

JOURNAL = """\
2026-08-01 * Consulting income
    assets:bank:checking            $1,000.00
    revenues:consulting

2026-08-02 * Split purchase
    expenses:groceries                 $60.00
    expenses:household                 $40.00
    assets:bank:checking

2026-08-03 * Grocery refund
    expenses:groceries                $-80.00
    assets:bank:checking

2026-08-04 * Coffee with bitcoin
    expenses:dining          0.00010000 BTC
    assets:bitcoin:exchange
"""


@pytest.fixture
def pclient(tmp_path):
    jd = tmp_path / "journal"
    jd.mkdir()
    (jd / "main.journal").write_text(JOURNAL)
    s = Settings(
        token=TOKEN,
        journal_dir=jd,
        git_commit=False,
        db_path=":memory:",
        secrets_dir=tmp_path / "secrets",
        dist_dir=tmp_path / "dist",
        scheduler="off",
        today=dt.date(2026, 8, 24),
    )
    c = TestClient(create_app(s))
    c.cookies.set("tally_token", TOKEN)
    return c


def test_summary_includes_revenues_and_refunds(pclient):
    r = pclient.get("/b/default/")
    assert "$1,000.00" in r.text  # In counts revenues:* like the feed does
    assert f"{MINUS}$20.00" in r.text  # Out: 60 + 40 - 80
    assert "+$980.00" in r.text  # Net


def test_split_refund_and_native_rows(pclient):
    r = pclient.get("/b/default/")
    assert "Split · Groceries + Household" in r.text  # split named, not attributed to one category
    assert "+$80.00" in r.text  # refund signed positive (and toned by amount, not kind)
    assert "0.00010000 BTC" in r.text  # native-only expense keeps its value instead of $0.00


def test_categories_reconcile_with_summary_and_carry_period(pclient):
    r = pclient.get("/b/default/categories", params={"period": "this month"})
    # net-negative category stays visible and the total matches Activity's Out figure
    assert "Groceries" in r.text and f"{MINUS}$20.00" in r.text and "$20.00" in r.text
    assert 'href="/b/default/accounts/expenses:household?period=this%20month"' in r.text


def test_category_account_shows_focused_postings_and_period(pclient):
    r = pclient.get("/b/default/accounts/expenses:groceries", params={"period": "this month"})
    assert f"{MINUS}$60.00" in r.text and "+$80.00" in r.text  # this account's postings, not the $100 split sum
    assert f"{MINUS}$100.00" not in r.text
    assert 'value="this month" selected' in r.text  # the drill-down keeps the chosen period


def test_sheet_shows_import_provenance(tmp_path):
    app = _make_app(tmp_path, single_file=False)
    c = TestClient(app)
    c.cookies.set("tally_token", TOKEN)
    c.post("/b/default/connectors/simplefin/sync")
    _poll_until_done(c, app.state.ctx.sync.list_runs(1)[0]["id"])
    c.post(
        "/b/default/connectors/simplefin/accounts/ACT-ally-checking-1/link",
        data={"new_account": "assets:bank:ally-checking", "assert_balance": "on", "action": "map"},
    )
    c.post("/b/default/connectors/simplefin/sync")
    _poll_until_done(c, app.state.ctx.sync.list_runs(1)[0]["id"])
    t = next(
        x for x in app.state.ctx.ledger.transactions("tag:ext_id") if not x.description.startswith("Opening balance")
    )
    r = c.get(f"/b/default/txn/{t.index}", headers={"HX-Request": "true"})
    assert r.status_code == 200
    assert "Written to" in r.text and "imports/simplefin" in r.text and "Sync run" in r.text


# ------------------------------------------------------- empty accounts
def test_balances_page_lists_declared_accounts_that_hold_nothing(declared_client):
    r = declared_client.get("/b/default/balances")
    assert r.status_code == 200
    # a mapped account drained to zero shows up in its own commodity, not just as $0.00
    assert 'href="/b/default/accounts/assets:fintech:strike:bitcoin"' in r.text and "0.00000000 BTC" in r.text
    # never-posted accounts are listed at $0.00
    assert 'href="/b/default/accounts/assets:fintech:strike:cash"' in r.text
    assert 'href="/b/default/accounts/assets:savings:emergency"' in r.text and "$0.00" in r.text
    # the declared roots and grouping parents are not rows of their own
    for root in ("assets", "liabilities"):
        assert f'class="row row-acct" href="/b/default/accounts/{root}"' not in r.text
        assert f'class="group-name" href="/b/default/accounts/{root}"' not in r.text
    # totals are untouched by the zero rows: $500 checking + 0.01 BTC at $100k, less $40 on the card
    assert "$1,500.00" in r.text and "$40.00" in r.text and "$1,460.00" in r.text
    # a row's meta line names what sits between its group and its leaf, not the group it is already listed under
    assert '<span class="row-meta">Strike</span>' in r.text and "Fintech · Strike" not in r.text


def test_subgroup_label_omits_the_group_the_row_is_listed_under():
    from tally_server.ui import present as pr

    assert pr.subgroup_label("assets:bank:georgiasown:savings") == "Georgiasown"
    assert pr.subgroup_label("assets:fintech:cash-app:bitcoin:cold") == "Cash App · Bitcoin"
    assert pr.subgroup_label("assets:bank:savings") == ""
    assert pr.subgroup_label("assets:cash") == ""


def test_account_page_lists_empty_children(declared_client):
    r = declared_client.get("/b/default/accounts/assets:fintech:strike")
    assert r.status_code == 200
    assert 'href="/b/default/accounts/assets:fintech:strike:bitcoin"' in r.text and "0.00000000 BTC" in r.text
    assert 'href="/b/default/accounts/assets:fintech:strike:cash"' in r.text
    r = declared_client.get("/b/default/accounts/assets:fintech:strike:bitcoin")
    assert r.status_code == 200 and "Withdraw to cold storage" in r.text


def test_fresh_books_still_show_the_empty_state(tmp_path):
    c = TestClient(_make_app(tmp_path, single_file=False))
    c.cookies.set("tally_token", TOKEN)
    r = c.get("/b/default/balances")
    assert (
        r.status_code == 200
        and "No asset accounts yet." in r.text
        and 'href="/b/default/accounts/assets"' not in r.text
    )
