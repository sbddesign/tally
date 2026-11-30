import pytest
from tally_core import AccountingTools, Ledger
from tally_core.writer import JournalWriter


@pytest.mark.parametrize(
    "leaf,neighbor",
    [("401(k)", "401k"), ("fund.a", "fundXa"), ("fund[1]", "fund1"), ("fund+", "fund"), ("fund$", "fundX")],
)
def test_literal_balance_rows_totals_empty_and_partial(tmp_path, leaf, neighbor):
    account = f"assets:retirement:{leaf}"
    other = f"assets:retirement:{neighbor}"
    main = tmp_path / "main.journal"
    main.write_text(f"account {account}\naccount {other}\nP 2026-01-01 BTC $100\n")
    ledger = Ledger(main)
    writer = JournalWriter(ledger, git_commit=False)
    tools = AccountingTools(ledger, writer)
    assert tools.account_balance(account) == f"{account}: $0.00"
    for target, amount in [(account, "$20"), (account + ":btc", "2 BTC"), (other, "$999")]:
        writer.append_transaction("2026-01-01", "Synthetic balance", [(target, amount), ("equity:opening", "")])
    result = tools.account_balance(account)
    assert f"{account}: $20.00" in result
    assert f"{account}:btc: 2.00000000 BTC" in result
    assert other + ": " not in result
    assert "TOTAL (in USD): $220.00" in result
    assert tools.account_balance(leaf.upper()) == result
    assert tools.account_balance(account.upper()) == result
    assert tools.account_balance(f"retirement:{leaf}") == result
    assert "No account matching" in tools.account_balance(account + "missing")
    assert "No account matching" in tools.account_balance("assets:.*")
    ledger.check()


def test_partial_path_matches_segments_not_similarly_named_paths(tmp_path):
    main = tmp_path / "main.journal"
    main.write_text(
        "account assets:bank:checking\naccount assets:riverbank:checking\naccount expenses:food:groceries\n"
    )
    tools = AccountingTools(Ledger(main))
    assert tools.account_balance("BANK:CHECKING") == "assets:bank:checking: $0.00"
    assert tools.account_balance("food:groceries") == "expenses:food:groceries: $0.00"
