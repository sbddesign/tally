"""Structured imports preserve exact fee amounts, validation, locking and journal-owned IDs."""

import concurrent.futures
from decimal import Decimal

import pytest
from tally_core import AccountingTools, JournalWriter, Ledger, layout
from tally_core.imports import balanced_postings
from tally_core.models import LedgerError
from tally_core.writer import Append, format_transaction


@pytest.fixture
def tools(tmp_path):
    ledger = Ledger(layout.init_journal_dir(tmp_path))
    writer = JournalWriter(ledger, git_commit=False)
    writer.commit(
        [Append("accounts.journal", "account assets:phoenix\naccount expenses:tips\naccount expenses:fees:lightning\n")]
    )
    return AccountingTools(ledger, writer)


def postings():
    return [
        {"account": "assets:phoenix", "amount": "-1008001", "currency": "msat"},
        {"account": "expenses:fees:lightning", "amount": "8001", "currency": "msat"},
        {"account": "expenses:tips", "currency": "BTC"},
    ]


def test_exact_fee_split_and_retry_after_recreating_tools(tools):
    result = tools.import_transaction("2026-08-01", "Tip", postings(), "phoenix:tip-1")
    assert result.startswith("Recorded:") and "-0.00001008001 BTC" in result and "0.00000008001 BTC" in result
    assert "0.00001000 BTC" in result
    tools.ledger.check()
    fresh = AccountingTools(tools.ledger, tools.writer)
    assert fresh.import_transaction("2026-08-01", "Tip", postings(), "phoenix:tip-1").startswith("Already imported:")
    assert len(tools.ledger.transactions()) == 1


def test_import_ext_id_must_keep_source_prefix(tools):
    result = tools.import_transaction("2026-08-01", "Tip", postings(), "tip-1")
    assert result.startswith("ERROR:")
    assert "source prefix" in result
    assert tools.ledger.transactions() == []


def test_concurrent_retries_record_once(tools):
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda _: tools.import_transaction("2026-08-01", "Tip", postings(), "phoenix:tip-1"), range(2))
        )
    assert sum(r.startswith("Recorded:") for r in results) == 1
    assert sum(r.startswith("Already imported:") for r in results) == 1
    assert len(tools.ledger.transactions()) == 1


@pytest.mark.parametrize(
    "change",
    [
        {"amount": "NaN"},
        {"amount": "1e-8"},
        {"amount": 0.1},
        {"amount": "1\nP 2026-01-01 BTC $1"},
        {"account": "assets:phoenix\n    expenses:tips  1 BTC"},
        {"account": "(assets:phoenix)"},
        {"account": "assets:phoenix  1 BTC"},
        {"currency": "BTC @@ $1"},
        {"extra": "ignored?"},
    ],
)
def test_rejects_malformed_nested_postings_without_writes(tools, change):
    legs = postings()
    legs[0].update(change)
    assert tools.import_transaction("2026-08-01", "Tip", legs, "phoenix:tip-1").startswith("ERROR:")
    assert tools.ledger.transactions() == []


def test_rejects_unbalanced_and_undeclared_accounts_then_allows_retry(tools):
    legs = postings()
    legs[2]["amount"] = "0.00002"
    assert "balance exactly" in tools.import_transaction("2026-08-01", "Tip", legs, "phoenix:tip-1")
    legs = postings()
    legs[2]["account"] = "expenses:typo"
    assert tools.import_transaction("2026-08-01", "Tip", legs, "phoenix:tip-1").startswith("ERROR:")
    assert tools.ledger.transactions() == []
    assert tools.import_transaction("2026-08-01", "Tip", postings(), "phoenix:tip-1").startswith("Recorded:")


def test_rejects_ambiguous_balancing_and_currency_conversion():
    with pytest.raises(LedgerError, match="only one"):
        balanced_postings([{"account": "a"}, {"account": "b"}])
    with pytest.raises(LedgerError, match="balance exactly"):
        balanced_postings([{"account": "a", "amount": "1", "currency": "BTC"}, {"account": "b", "amount": "-1"}])
    # Decimal arithmetic cannot round away a tiny fee beside a large principal.
    rendered = balanced_postings(
        [
            {"account": "a", "amount": "-100000000.00000000001", "currency": "BTC"},
            {"account": "b", "amount": "0.00000000001", "currency": "BTC"},
            {"account": "c", "currency": "BTC"},
        ]
    )
    assert Decimal(rendered[2][1].split()[0]) == Decimal("100000000")


def test_balance_check_records_exact_id_and_rejects_mismatch_atomically(tools):
    check = [{"account": "assets:phoenix", "amount": "0", "currency": "msat", "balance": "0"}]
    bad = [{**check[0], "balance": "1"}]
    before = tools.ledger.journal.read_text()
    assert tools.import_transaction("2026-08-01", "Phoenix balance", bad, "phoenix:balance-1").startswith("ERROR:")
    assert tools.ledger.journal.read_text() == before
    assert not (tools.ledger.journal_dir / "manual/2026-08.journal").exists()
    result = tools.import_transaction("2026-08-01", "Phoenix balance", check, "phoenix:balance-1")
    assert result.startswith("Recorded:")
    assert "0.00000000 BTC = 0.00000000 BTC" in result
    assert "ext_id:phoenix:balance-1" in result
    assert len(tools.ledger.transactions()) == 1
    assert tools.ledger.check() is None


def test_assertion_on_imported_movement_rolls_back_and_can_retry(tools):
    legs = postings()
    legs[0]["balance"] = "0"  # Before the movement, the wallet was at zero.
    assert tools.import_transaction("2026-08-01", "Tip", legs, "phoenix:tip-1").startswith("ERROR:")
    assert tools.ledger.transactions() == []
    legs[0]["balance"] = "-1008001"
    assert tools.import_transaction("2026-08-01", "Tip", legs, "phoenix:tip-1").startswith("Recorded:")
    assert tools.ledger.check() is None


def test_assertion_import_precedes_last_included_assertion_file(tools):
    later = "2026-08-03 * Later balance\n    assets:phoenix  0 BTC = -0.00001008001 BTC\n"
    # The new manual file must be inserted before an assertion include that already exists.
    movement = format_transaction("2026-08-01", "Tip", balanced_postings(postings()), tags={"ext_id": "phoenix:tip-1"})
    tools.writer.commit([Append("imports/example/2026-08.journal", movement)])
    tools.writer.commit([Append("imports/example/assertions.journal", later)])
    assert not (tools.ledger.journal_dir / "manual/2026-08.journal").exists()
    check = [{"account": "assets:phoenix", "amount": "0", "currency": "msat", "balance": "-1008001"}]
    assert tools.import_transaction("2026-08-02", "Phoenix balance", check, "phoenix:balance-2").startswith("Recorded:")
    includes = tools.ledger.journal.read_text()
    assert includes.index("include manual/2026-08.journal") < includes.index(
        "include imports/example/assertions.journal"
    )
    assert tools.ledger.check() is None


def test_single_file_balance_check_and_rejected_assertion(tmp_path):
    journal = tmp_path / "book.journal"
    journal.write_text("2026-08-01 Opening\n    assets:cash  $10\n    equity:opening  $-10\n")
    ledger = Ledger(journal)
    tools = AccountingTools(ledger, JournalWriter(ledger, git_commit=False))
    before = journal.read_text()
    check = [{"account": "assets:cash", "amount": "0", "balance": "11"}]
    assert tools.import_transaction("2026-08-02", "Cash check", check, "manual:check-1").startswith("ERROR:")
    assert journal.read_text() == before
    check[0]["balance"] = "10"
    assert tools.import_transaction("2026-08-02", "Cash check", check, "manual:check-1").startswith("Recorded:")
    assert "ext_id:manual:check-1" in journal.read_text()
    assert "= $10.00" in journal.read_text()
    assert ledger.check() is None


@pytest.mark.parametrize("balance", ["NaN", "1e2", "1\n    equity:opening $1", 1, None])
def test_rejects_invalid_balance_without_write(tools, balance):
    check = [{"account": "assets:phoenix", "amount": "0", "balance": balance}]
    assert tools.import_transaction("2026-08-01", "Check", check, "phoenix:check-1").startswith("ERROR:")
    assert tools.ledger.transactions() == []


def test_assertion_requires_explicit_amount_and_zero_posting_requires_assertion(tools):
    inferred = [{"account": "assets:phoenix", "balance": "0"}, {"account": "expenses:tips", "amount": "0"}]
    assert "explicit posting amount" in tools.import_transaction("2026-08-01", "Check", inferred, "phoenix:check-1")
    zero = [{"account": "assets:phoenix", "amount": "0"}, {"account": "expenses:tips", "amount": "0"}]
    assert "assert a balance" in tools.import_transaction("2026-08-01", "Check", zero, "phoenix:check-1")
    assert tools.ledger.transactions() == []


def test_single_posting_claimed_balance_in_amount_gets_the_balance_check_shape(tools):
    # #163 eval: the model put a claimed balance in amount, then invented an equity leg.
    for posting in (
        {"account": "assets:phoenix", "amount": "0.43", "currency": "BTC"},
        {"account": "assets:phoenix", "amount": "0.43", "currency": "BTC", "balance": "0.43"},
        {"account": "assets:phoenix", "currency": "BTC"},
    ):
        result = tools.import_transaction("2026-08-01", "Check", [posting], "phoenix:check-1")
        assert 'set amount to "0"' in result and "Do not add a counter posting" in result
    assert tools.ledger.transactions() == []


@pytest.mark.parametrize(
    "legs",
    [
        # Passed hledger at the asserted posting, then moved the account past the claimed balance.
        [
            {"account": "assets:phoenix", "amount": "0", "currency": "BTC", "balance": "0"},
            {"account": "assets:phoenix", "amount": "-1", "currency": "BTC"},
            {"account": "expenses:tips", "amount": "1", "currency": "BTC"},
        ],
        # The same account and currency once normalized, and with the movement first.
        [
            {"account": "assets:phoenix", "amount": "-1", "currency": "msat"},
            {"account": "assets:phoenix", "amount": "0", "currency": "BTC", "balance": "-0.00000000001"},
            {"account": "expenses:tips", "amount": "1", "currency": "msat"},
        ],
        # An inferred amount is a posting too.
        [
            {"account": "assets:phoenix", "amount": "-1", "currency": "BTC", "balance": "-1"},
            {"account": "assets:phoenix", "currency": "BTC"},
        ],
    ],
)
def test_asserted_account_may_appear_once_per_currency(tools, legs):
    before = tools.ledger.journal.read_text()
    result = tools.import_transaction("2026-08-01", "Check", legs, "phoenix:check-1")
    assert "only once per currency" in result
    assert tools.ledger.journal.read_text() == before
    assert tools.ledger.transactions() == []


def test_assertion_may_share_an_account_with_another_currency(tools):
    legs = [
        {"account": "assets:phoenix", "amount": "0", "currency": "BTC", "balance": "0"},
        {"account": "assets:phoenix", "amount": "-1", "currency": "USD"},
        {"account": "expenses:tips", "amount": "1", "currency": "USD"},
    ]
    assert tools.import_transaction("2026-08-01", "Check", legs, "phoenix:check-1").startswith("Recorded:")
    assert tools.ledger.check() is None


def test_assertion_binds_after_the_net_movement_on_its_posting(tmp_path):
    journal = tmp_path / "book.journal"
    journal.write_text("2026-08-01 Opening\n    assets:cash  $10\n    equity:opening  $-10\n")
    ledger = Ledger(journal)
    tools = AccountingTools(ledger, JournalWriter(ledger, git_commit=False))
    legs = [
        {"account": "assets:cash", "amount": "-1", "balance": "9"},
        {"account": "expenses:food", "amount": "1"},
    ]
    assert tools.import_transaction("2026-08-02", "Cash", legs, "bank:ending-balance").startswith("Recorded:")
    assert "= $9.00" in journal.read_text()
    assert ledger.check() is None
