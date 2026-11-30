import shutil
import subprocess
from concurrent.futures import ThreadPoolExecutor

import pytest
from tally_core import layout
from tally_core.fixtures import SAMPLE_JOURNAL
from tally_core.ledger import Ledger
from tally_core.models import LedgerError
from tally_core.tools import AccountingTools
from tally_core.writer import JournalWriter


@pytest.mark.parametrize("multi", [False, True])
def test_create_visible_without_postings_and_idempotent(tmp_path, multi):
    if multi:
        main = layout.init_journal_dir(tmp_path)
    else:
        main = tmp_path / "main.journal"
        shutil.copyfile(SAMPLE_JOURNAL, main)
    ledger = Ledger(main)
    tools = AccountingTools(ledger)
    before = ledger.transactions()
    for root in ("assets", "liabilities", "expenses", "income", "equity"):
        name = f"{root}:new:test"
        assert tools.add_account(name) == f"Created account {name}."
        assert name in tools.list_accounts()
        assert f"{name}: $0.00" in tools.account_balance(name)
        assert tools.add_account(name) == f"Account {name} already declared."
        target = tmp_path / layout.ACCOUNTS if multi else main
        assert target.read_text().count(f"account {name}\n") == 1
    assert ledger.transactions() == before
    ledger.check()


@pytest.mark.parametrize(
    "name",
    [
        None,
        "",
        "expenses::fee",
        "expenses: fee",
        "expenses:fee:",
        "expenses:fee\ninclude /tmp/secret",
        "expenses:fee\r",
        "expenses:fee\x00",
        "expenses:fee\tUSD",
        "expenses:fee  ; type:A",
        "expenses:fee;type:A",
        "expenses:(fee)",
        "expenses:[fee]",
        "expenses:fee=2",
        "expenses:-fee",
        "expenses:!fee",
        "expenses:fee\x7f",
        "expense:fee",
        "expenses:fee\u0085hidden",
        "expenses:fee\u2028hidden",
        "expenses:fee\u2029hidden",
    ],
)
def test_rejects_invalid_paths_without_writing(tmp_path, name):
    main = layout.init_journal_dir(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.journal")}
    assert AccountingTools(Ledger(main)).add_account(name).startswith("ERROR:")
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.journal")} == before


def test_concurrent_declaration_and_audit(tmp_path):
    main = layout.init_journal_dir(tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    for key, value in [
        ("user.name", "Synthetic Journal Test"),
        ("user.email", "test@example.invalid"),
        ("commit.gpgsign", "false"),
    ]:
        subprocess.run(["git", "-C", str(tmp_path), "config", key, value], check=True)

    def create(_):
        return JournalWriter(Ledger(main)).declare_accounts(["expenses:fees:new", "expenses:fees:new"])

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(create, range(8)))
    assert sum(bool(result) for result in results) == 1
    assert (tmp_path / layout.ACCOUNTS).read_text().count("account expenses:fees:new\n") == 1
    log = subprocess.check_output(["git", "-C", str(tmp_path), "log", "--format=%s"], text=True)
    assert log.strip() == "tally: declare expenses:fees:new"


@pytest.mark.parametrize("multi", [False, True])
def test_declaration_allows_interior_brackets_but_not_virtual_wrappers(tmp_path, multi):
    main = layout.init_journal_dir(tmp_path) if multi else tmp_path / "main.journal"
    if not multi:
        shutil.copyfile(SAMPLE_JOURNAL, main)
    ledger = Ledger(main)
    writer = JournalWriter(ledger)
    for name in ("assets:retirement:401(k)", "expenses:fees:service[monthly]"):
        assert writer.declare_accounts([name]) == [name]
        assert name in ledger.account_names(declared_only=True)
        assert writer.declare_accounts([name]) == []
    before = {p: p.read_bytes() for p in tmp_path.glob("*.journal")}
    for name in ("(assets:retirement)", "[assets:retirement]", "assets:(retirement)", "assets:[retirement]"):
        with pytest.raises(LedgerError, match="plain colon-separated path"):
            writer.declare_accounts([name])
        assert {p: p.read_bytes() for p in before} == before
    ledger.check()


def test_declaration_rolls_back_failed_check(tmp_path, monkeypatch):
    main = layout.init_journal_dir(tmp_path)
    ledger = Ledger(main)
    before = (tmp_path / layout.ACCOUNTS).read_bytes()

    def fail(*args, **kwargs):
        raise LedgerError("synthetic check failure")

    monkeypatch.setattr(ledger, "check", fail)
    assert "synthetic check failure" in AccountingTools(ledger).add_account("expenses:new")
    assert (tmp_path / layout.ACCOUNTS).read_bytes() == before
