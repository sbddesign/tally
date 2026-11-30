"""Offline tests (no model needed): the hledger wrapper and the tools."""

import datetime as dt
import shutil

import pytest
from tally_core.fixtures import SAMPLE_JOURNAL
from tally_core.ledger import Ledger
from tally_core.models import parse_amount, parse_amounts
from tally_core.periods import resolve_period
from tally_core.tools import AccountingTools

FIXTURE = SAMPLE_JOURNAL
TODAY = dt.date(2026, 8, 18)


@pytest.fixture
def journal(tmp_path):
    p = tmp_path / "main.journal"
    shutil.copyfile(FIXTURE, p)
    return p


@pytest.fixture
def tools(journal):
    return AccountingTools(Ledger(journal, today=TODAY))


def test_parse_amounts():
    assert parse_amount("$1,234.50").quantity == 1234.5
    assert parse_amount("-$5.00").quantity == -5.0
    a = parse_amount("0.42000000 BTC")
    assert (a.quantity, a.commodity) == (0.42, "BTC")
    assert [x.commodity for x in parse_amounts("$10.00, 0.5 BTC")] == ["$", "BTC"]


def test_preserve_assertions_without_treating_deposits_as_checks(tmp_path):
    journal = tmp_path / "assertions.journal"
    journal.write_text(
        "2026-09-01 Deposit\n    assets:btc  1 BTC = 1 BTC\n    equity:opening-balances\n\n"
        "2026-09-02 Expected balance\n    assets:btc  0 BTC ==* 1 BTC\n"
    )
    ledger = Ledger(journal)
    ledger.check()
    deposit, check = ledger.transactions("")
    assert not deposit.is_balance_check
    assert check.is_balance_check
    assert check.postings[0].assertion_text == "==* 1.00000000 BTC"
    assert check.to_dict()["postings"][0]["balance_assertion"]["quantity"] == 1
    assert check.postings[0].amounts[0].quantity == 0


def test_latest_price_is_usd_and_accepts_timestamped_directives(tmp_path):
    journal = tmp_path / "prices.journal"
    journal.write_text("P 2026-09-01 12:30:00 BTC $80000.12\nP 2026-09-02 BTC 70000 EUR\n")
    assert Ledger(journal).latest_price_entry("BTC") == ("2026-09-01", 80000.12)


def test_resolve_period():
    assert resolve_period("last month", TODAY) == "2026-07-01..2026-08-01"
    assert resolve_period("this month", TODAY) == "2026-08-01..2026-08-19"
    assert resolve_period("july", TODAY) == "2026-07"
    assert resolve_period("December", TODAY) == "2025-12"
    assert resolve_period("2026-07", TODAY) == "2026-07"
    assert resolve_period("last 3 months", TODAY) == "2026-05-01..2026-08-19"
    assert resolve_period("all", TODAY) is None


def test_net_worth_and_debt(tools):
    nw = tools.net_worth()
    assert "NET WORTH (assets - liabilities): $174,581.60" in nw
    assert "TOTAL DEBT: $243,065.35" in tools.total_debt()


def test_bitcoin(tools):
    out = tools.bitcoin_holdings()
    assert "TOTAL BITCOIN: 0.43300000 BTC" in out
    assert "$49,795.00" in out


def test_spending(tools):
    out = tools.spending_by_category("last month")
    assert out.splitlines()[1].strip().startswith("dining: $1,941.60")
    assert "TOTAL SPENDING: $4,235.21" in out
    assert "No expenses" in tools.spending_by_category("2019")


def test_unusual(tools):
    out = tools.find_unusual_transactions()
    assert "UNKNOWN MERCHANT XJ-9921" in out
    assert out.index("HIGHLY UNUSUAL") < out.index("POSSIBLE DUPLICATE")


def test_search(tools):
    assert "486.00" in tools.search_transactions("Delta")
    assert "9 transaction(s)" in tools.search_transactions("netflix")
    assert "No transactions" in tools.search_transactions("zzz-nothing")


def test_add_transaction_and_rollback(tools, journal):
    out = tools.add_transaction(
        "2026-08-18", "Trader Joe's", 45.20, "liabilities:credit-card:visa", "expenses:groceries"
    )
    assert "Recorded" in out
    text = journal.read_text()
    assert "2026-08-18 Trader Joe's" in text and "$45.20" in text
    assert "45.20" in tools.search_transactions("Trader")
    before = journal.read_text()
    bad = tools.add_transaction("not-a-date", "x", 1, "a", "b")
    assert bad.startswith("ERROR")
    assert journal.read_text() == before
    assert not (journal.parent / "main.journal.tmp").exists()


def test_missing_journal(tmp_path):
    t = AccountingTools(Ledger(tmp_path / "main.journal", today=TODAY))
    assert "empty" in t.list_accounts()
    assert "Recorded" in t.add_transaction("2026-08-18", "Coffee", 4, "assets:cash", "expenses:coffee")
    assert (tmp_path / "main.journal").exists()


def test_monthly_summary_and_drilldown(tools):
    out = tools.monthly_summary("this year")
    assert "Highest-spending month: 2026-07 ($4,235.21)" in out
    assert "AVERAGE per month: income $7,956.25 / expenses $2,110.42" in out
    drill = tools.spending_by_category("this year", "interest")
    assert "interest:mortgage: $9,356.00" in drill
    assert "TOTAL spent across all 8 matching transaction(s): $1,172.74" in tools.search_transactions(
        "Kroger", "this year", 3
    )


def test_transactions_carry_tags(tools, journal):
    journal.write_text(
        journal.read_text()
        + "\n2026-08-18 Tagged  ; ext_id:simplefin:abc, connector:simplefin\n    expenses:misc  $1.00\n    assets:bank:checking\n"
    )
    txns = tools.ledger.transactions("tag:ext_id")
    assert len(txns) == 1 and txns[0].tags["ext_id"] == "simplefin:abc"


def test_refresh_without_connectors(tools):
    assert tools.refresh_account("checking").startswith("ERROR")
    tools.refresher = lambda account: f"refreshed {account or 'all'}"
    assert tools.refresh_account() == "refreshed all"
    assert tools.refresh_account("ally") == "refreshed ally"


def test_balances_can_include_declared_accounts_that_hold_nothing(tmp_path):
    from tally_core import layout
    from tally_core.models import Amount

    main = layout.init_journal_dir(tmp_path)
    with (tmp_path / layout.ACCOUNTS).open("a") as f:
        f.write(
            "account assets:bank:checking\naccount assets:strike:bitcoin\naccount assets:strike:cash\n"
            "account assets:strike\naccount assets:wallet\naccount assets:wallet:cash\naccount cash\n"
        )
    with (tmp_path / layout.PRICES).open("a") as f:
        f.write("P 2026-08-10 BTC $100,000.00\n")
    (tmp_path / "manual").mkdir()
    (tmp_path / "manual" / "2026-08.journal").write_text(
        "2026-08-01 in\n    assets:bank:checking   $10.00\n    equity:unclassified\n\n"
        "2026-08-02 buy\n    assets:strike:bitcoin   0.5 BTC\n    equity:unclassified\n\n"
        "2026-08-03 out\n    assets:strike:bitcoin  -0.5 BTC\n    equity:unclassified\n\n"
        "2026-08-04 receive\n    assets:wallet   0.1 BTC\n    equity:unclassified\n\n"
        "2026-08-05 sweep\n    assets:wallet  -0.1 BTC\n    assets:wallet:cash   0.1 BTC\n"
    )
    with main.open("a") as f:
        f.write("include manual/2026-08.journal\n")
    ledger = Ledger(main, today=TODAY)

    assert dict(ledger.balances("assets")) == {
        "assets:bank:checking": [Amount(10.0, "$")],
        "assets:wallet:cash": [Amount(0.1, "BTC")],
    }
    assert dict(ledger.balances("assets", empty=True)) == {
        "assets:bank:checking": [Amount(10.0, "$")],
        "assets:strike:bitcoin": [Amount(0.0, "BTC")],  # net zero keeps its commodity
        "assets:strike:cash": [],  # never posted: no commodity to report
        "assets:wallet": [Amount(0.0, "BTC")],  # a parent with its own (net-zero) postings is a holding
        "assets:wallet:cash": [Amount(0.1, "BTC")],
        # `assets` and `assets:strike` were never posted to and only group rows below them: not listed
    }
    # a never-posted declared account with nothing below it is listed whatever its depth
    assert dict(ledger.balances("", empty=True))["cash"] == []
    assert "assets" not in dict(ledger.balances("", empty=True))
    by_root = dict(ledger.balances("", empty=True, depth=1))
    assert by_root["assets"] == [Amount(10.0, "$"), Amount(0.1, "BTC")] and by_root["income"] == []
    assert dict(ledger.balances("assets", empty=True, in_base=True))["assets:strike:bitcoin"] == [Amount(0.0, "$")]
    assert ledger.balances("acct:^assets:strike:bitcoin$", empty=True) == [
        ("assets:strike:bitcoin", [Amount(0.0, "BTC")])
    ]
    assert ledger.total("assets") == 10010.0


def test_search_preserves_multiword_description_and_period(tools):
    result = tools.search_transactions("Home Depot", "2026-05")
    assert "Home Depot" in result and "212.45" in result
    assert "Opening balances" not in result
    assert "No transactions" in tools.search_transactions("Home Depot", "2026-06")
    assert "Home Depot" in tools.search_transactions("  hOmE dEpOt  ")


def test_search_empty_single_word_and_account_fallback(tools):
    assert "transaction(s) found" in tools.search_transactions("   ")
    assert "Home Depot" in tools.search_transactions("Home")
    result = tools.search_transactions("expenses:transportation:fuel")
    assert "expenses:transportation:fuel" in result
    assert "Opening balances" not in result


def test_search_treats_punctuation_and_query_operators_as_literal_text(tmp_path):
    journal = tmp_path / "main.journal"
    journal.write_text("""2026-05-01 ACME [West] Shop
    expenses:home office  $12
    assets:cash

2026-05-02 Unrelated
    expenses:home  $9
    assets:cash
""")
    tools = AccountingTools(Ledger(journal, today=TODAY))
    assert "ACME [West] Shop" in tools.search_transactions("ACME [West]")
    result = tools.search_transactions("home office")
    assert "ACME [West] Shop" in result and "Unrelated" not in result
    assert "No transactions" in tools.search_transactions("not:ACME")
    assert "No transactions" in tools.search_transactions(".*")


def test_filtered_spending_share_uses_all_expenses(tools):
    result = tools.spending_by_category("last month", "dining")
    assert "dining: $1,941.60 (46% of all spending)" in result
    assert "CATEGORY SUBTOTAL: $1,941.60" in result
    assert "TOTAL SPENDING: $4,235.21" in result
    assert "No expenses in category" in tools.spending_by_category("last month", "missing")


def test_spending_percentages_with_zero_net_total(tmp_path):
    journal = tmp_path / "main.journal"
    journal.write_text("""2026-07-01 Purchase
    expenses:dining  $10
    assets:cash

2026-07-02 Refund
    expenses:travel  $-10
    assets:cash
""")
    tools = AccountingTools(Ledger(journal, today=TODAY))
    result = tools.spending_by_category("last month", "dining")
    assert "CATEGORY SUBTOTAL: $10.00" in result and "TOTAL SPENDING: $0.00" in result
    assert "share unavailable: total spending is zero" in result
    assert "100%" not in result
    all_categories = tools.spending_by_category("last month")
    assert "TOTAL SPENDING: $0.00" in all_categories
    assert "CATEGORY SUBTOTAL" not in all_categories
