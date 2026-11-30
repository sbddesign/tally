import json
from concurrent.futures import ThreadPoolExecutor

import pytest
from tally_core import AccountingTools, Ledger, layout
from tally_core.writer import JournalWriter, Replace


@pytest.fixture
def books(tmp_path):
    main = layout.init_journal_dir(tmp_path)
    ledger = Ledger(main)
    tools = AccountingTools(ledger, JournalWriter(ledger, git_commit=False))
    for name in ("assets:wallet", "expenses:fees", "expenses:food", "expenses:tips"):
        tools.add_account(name)
    result = tools.import_transaction(
        "2026-08-01",
        "Synthetic payment",
        [
            {"account": "assets:wallet", "amount": "-101", "currency": "USD"},
            {"account": "expenses:fees", "amount": "1", "currency": "USD"},
            {"account": "equity:unclassified", "amount": "100", "currency": "USD"},
        ],
        "fixture:payment",
    )
    assert not result.startswith("ERROR:"), result
    return tools


def inspected(tools):
    result = json.loads(tools.inspect_transactions("Synthetic payment"))
    return result["revision"], result["transactions"][0]


def test_inspection_exposes_identity_and_exact_postings(books):
    before = {p: p.read_bytes() for p in books.ledger.journal_dir.rglob("*.journal")}
    _, txn = inspected(books)
    assert txn["ext_id"] == "fixture:payment"
    assert txn["ext_ids"] == ["fixture:payment"]
    assert txn["raw_descriptor"] is None
    assert [(p["account"], p["amounts"]) for p in txn["postings"]] == [
        ("assets:wallet", [{"amount": "-101.00", "currency": "$"}]),
        ("expenses:fees", [{"amount": "1.00", "currency": "$"}]),
        ("equity:unclassified", [{"amount": "100.00", "currency": "$"}]),
    ]
    assert before == {p: p.read_bytes() for p in before}


def test_inspection_preserves_full_descriptor_and_ambiguous_identity(tmp_path):
    main = tmp_path / "main.journal"
    entry = (
        "2026-08-01 Acme Coffee\n"
        "    ; ext_id: fixture:Mixed.ID-1\n"
        "    ; ext_id: fixture:Other-ID\n"
        "    ; desc: ACME, COFFEE 555-0100, ATLANTA\n"
        "    assets:wallet  $-19.99\n"
        "    expenses:food\n"
    )
    main.write_text(entry)
    tools = AccountingTools(Ledger(main))
    txn = json.loads(tools.inspect_transactions())["transactions"][0]
    assert txn["ext_id"] is None
    assert txn["ext_ids"] == ["fixture:Mixed.ID-1", "fixture:Other-ID"]
    assert txn["raw_descriptor"] == "ACME, COFFEE 555-0100, ATLANTA"
    assert txn["journal_entry"] == entry
    assert txn["postings"][1]["amounts"] == [{"amount": "19.99", "currency": "$"}]


def test_inspection_keeps_millisatoshi_and_cost_precision(tmp_path):
    main = tmp_path / "main.journal"
    entry = "2026-08-01 Precise cost\n    assets:btc  -0.00000001001 BTC @@ $1.23456789012\n    expenses:food\n"
    main.write_text(entry)
    txn = json.loads(AccountingTools(Ledger(main)).inspect_transactions())["transactions"][0]
    assert txn["journal_entry"] == entry
    assert txn["postings"][0]["amounts"] == [{"amount": "-0.00000001001", "currency": "BTC"}]
    assert txn["postings"][0]["has_cost"] is True
    assert txn["postings"][1]["amounts"] == [{"amount": "1.23456789012", "currency": "$"}]


def test_inspection_groups_mixed_inferred_amounts_and_marks_virtual_and_assertions(tmp_path):
    main = tmp_path / "main.journal"
    main.write_text(
        "2026-08-01 Mixed\n"
        "    assets:wallet  1 USD\n"
        "    assets:btc  2 BTC\n"
        "    equity:opening\n\n"
        "2026-08-02 Virtual\n"
        "    (expenses:budget)  3 USD\n\n"
        "2026-08-03 Assertion\n"
        "    assets:wallet  0 USD = 1 USD\n"
        "    equity:opening  0 USD\n"
    )
    txns = json.loads(AccountingTools(Ledger(main)).inspect_transactions())["transactions"]
    assert txns[0]["postings"][0]["has_balance_assertion"] is True
    assert txns[1]["postings"][0]["account"] == "expenses:budget"
    assert txns[1]["postings"][0]["type"] == "VirtualPosting"
    assert txns[2]["postings"][2]["amounts"] == [
        {"amount": "-2", "currency": "BTC"},
        {"amount": "-1", "currency": "USD"},
    ]
    assert txns[2]["ext_id"] is None and txns[2]["ext_ids"] == []


def test_inspection_refuses_disagreeing_exports(books, monkeypatch):
    original = books.ledger._csv

    def mismatched(*args):
        rows = original(*args)
        rows[0]["account"] = "assets:other"
        return rows

    monkeypatch.setattr(books.ledger, "_csv", mismatched)
    transaction = json.loads(books.inspect_transactions())["transactions"][0]
    assert transaction["postings"] is None
    assert "exports disagree" in transaction["postings_error"]
    assert "Synthetic payment" in transaction["journal_entry"]


def test_inspection_normalizes_decimal_comma_without_losing_digits(tmp_path):
    main = tmp_path / "main.journal"
    main.write_text(
        "commodity 1.000,00 EUR\n\n"
        "2026-08-01 European statement\n"
        "    assets:wallet  -9007199254740993,123456789012 EUR\n"
        "    expenses:food\n"
    )
    txn = json.loads(AccountingTools(Ledger(main)).inspect_transactions())["transactions"][0]
    assert txn["postings"][0]["amounts"] == [{"amount": "-9007199254740993.123456789012", "currency": "EUR"}]
    assert txn["postings"][1]["amounts"] == [{"amount": "9007199254740993.123456789012", "currency": "EUR"}]


def test_inspection_enumerates_all_pages_with_stable_same_date_order(tmp_path):
    main = tmp_path / "main.journal"
    main.write_text(
        "\n".join(
            f"2026-08-01 Purchase {i}\n    ; ext_id: fixture:{i}\n    assets:wallet  $-1\n    expenses:food  $1\n"
            for i in range(235)
        )
    )
    tools = AccountingTools(Ledger(main))
    first = json.loads(tools.inspect_transactions("assets:wallet", 100))
    second = json.loads(tools.inspect_transactions("assets:wallet", 100, first["next_offset"], first["revision"]))
    third = json.loads(tools.inspect_transactions("assets:wallet", 100, second["next_offset"], first["revision"]))
    assert [p["returned"] for p in (first, second, third)] == [100, 100, 35]
    assert [p["offset"] for p in (first, second, third)] == [0, 100, 200]
    assert all(p["total"] == 235 and p["revision"] == first["revision"] for p in (first, second, third))
    assert [p["has_more"] for p in (first, second, third)] == [True, True, False]
    assert third["next_offset"] is None
    assert [t["ext_id"] for p in (first, second, third) for t in p["transactions"]] == [
        f"fixture:{i}" for i in reversed(range(235))
    ]
    empty = json.loads(tools.inspect_transactions("assets:wallet", 100, 999, first["revision"]))
    assert empty["total"] == 235 and empty["returned"] == 0 and empty["has_more"] is False


def test_inspection_refuses_pagination_without_revision_or_after_a_write(books):
    first = json.loads(books.inspect_transactions(limit=1))
    assert "require expected_revision" in books.inspect_transactions(limit=1, offset=1)
    books.add_transaction("2026-08-01", "Another", 1, "assets:wallet", "expenses:food")
    assert "book changed" in books.inspect_transactions(limit=1, offset=1, expected_revision=first["revision"])
    assert "book changed" in books.inspect_transactions(expected_revision=first["revision"])
    restarted = json.loads(books.inspect_transactions(limit=1))
    assert restarted["total"] == 2 and restarted["has_more"] is True


def test_exact_inspection_never_returns_a_substring_or_normalizes_identity(books):
    books.writer.append_transaction(
        "2026-08-02",
        "Neighbor",
        [("assets:wallet", "$-1"), ("equity:unclassified", "$1")],
        tags={"ext_id": "fixture:payment-extra"},
    )
    before = {p: p.read_bytes() for p in books.ledger.journal_dir.rglob("*.journal")}
    exact = json.loads(books.inspect_transactions(ext_id="fixture:payment", limit=1))
    assert exact["total"] == exact["returned"] == 1 and not exact["has_more"]
    assert exact["transactions"][0]["ext_id"] == "fixture:payment"
    for identity in ("payment", "fixture:pay", "Fixture:payment", " fixture:payment", "fixture:payment "):
        assert json.loads(books.inspect_transactions(ext_id=identity))["total"] == 0
    assert "not both" in books.inspect_transactions(query="payment", ext_id="fixture:payment")
    assert "must be strings" in books.inspect_transactions(ext_id=True)
    assert "must be strings" in books.inspect_transactions(query=1)
    assert before == {p: p.read_bytes() for p in before}
    books.writer.append_transaction(
        "2026-08-03",
        "Duplicate identity",
        [("assets:wallet", "$-2"), ("equity:unclassified", "$2")],
        tags={"ext_id": "fixture:payment"},
    )
    first = json.loads(books.inspect_transactions(ext_id="fixture:payment", limit=1))
    second = json.loads(
        books.inspect_transactions(ext_id="fixture:payment", limit=1, offset=1, expected_revision=first["revision"])
    )
    assert first["total"] == second["total"] == 2
    assert first["has_more"] and not second["has_more"]
    assert first["transactions"][0]["description"] == "Duplicate identity"
    assert second["transactions"][0]["description"] == "Synthetic payment"
    assert "book changed" in books.inspect_transactions(ext_id="fixture:payment", expected_revision=exact["revision"])


@pytest.mark.parametrize("args", [{"limit": 0}, {"limit": 101}, {"limit": True}, {"offset": -1}, {"offset": False}])
def test_inspection_rejects_invalid_page_parameters(books, args):
    assert books.inspect_transactions(**args).startswith("ERROR:")


def test_inspection_searches_full_descriptors_and_exact_id_text_as_literal_substrings(tmp_path):
    main = tmp_path / "main.journal"
    main.write_text(
        "2026-08-01 Acme Coffee\n"
        "    ; ext_id: fixture:Mixed.ID-1\n"
        "    ; desc: ACME, STORE 555-0100, ATLANTA\n"
        "    assets:wallet  $-19.99\n"
        "    expenses:food\n"
    )
    tools = AccountingTools(Ledger(main))
    for query in ("acme coffee", "assets:wallet", "STORE 555-0100, ATLANTA", "fixture:mixed.id-1", "mixed.id"):
        result = json.loads(tools.inspect_transactions(query))
        assert result["total"] == result["returned"] == 1
        assert result["transactions"][0]["ext_id"] == "fixture:Mixed.ID-1"
    result = json.loads(tools.inspect_transactions("STORE.*ATLANTA"))
    assert result["total"] == result["returned"] == 0
    assert result["next_offset"] is None and result["has_more"] is False


def test_exact_id_targets_the_right_twin_after_numeric_ids_shift(tmp_path):
    main = tmp_path / "main.journal"
    twins = "\n".join(
        f"2026-08-01 Same purchase\n    ; ext_id: fixture:{name}\n    assets:wallet  $-10\n    equity:unclassified  $10\n"
        for name in ("first", "Second.ID-2")
    )
    main.write_text("account expenses:food\n\n" + twins)
    ledger = Ledger(main)
    tools = AccountingTools(ledger, JournalWriter(ledger, git_commit=False))
    before = json.loads(tools.inspect_transactions())
    original_id = next(t["transaction_id"] for t in before["transactions"] if t["ext_id"] == "fixture:Second.ID-2")
    with tools.writer.batch("synthetic late sync") as batch:
        batch.apply(
            [
                Replace(
                    "main.journal",
                    "2026-07-01 Late arrival\n    assets:wallet  $1\n    equity:opening\n\n" + main.read_text(),
                )
            ]
        )
    args = {"ext_id": "fixture:Second.ID-2", "from_account": "equity:unclassified", "to_account": "expenses:food"}
    assert "book changed" in tools.categorize_transaction(expected_revision=before["revision"], **args)
    after_sync = json.loads(tools.inspect_transactions())
    target = next(t for t in after_sync["transactions"] if t["ext_id"] == args["ext_id"])
    assert target["transaction_id"] != original_id
    assert tools.categorize_transaction(expected_revision=after_sync["revision"], **args).startswith("Updated")
    inspected_rows = json.loads(tools.inspect_transactions())
    by_id = {t["ext_id"]: t for t in inspected_rows["transactions"]}
    assert "expenses:food" in by_id[args["ext_id"]]["journal_entry"]
    assert "equity:unclassified" in by_id["fixture:first"]["journal_entry"]
    replacement = by_id[args["ext_id"]]["journal_entry"].replace("Same purchase", "Corrected purchase")
    assert tools.update_transaction(
        ext_id=args["ext_id"], expected_revision=inspected_rows["revision"], journal_entry=replacement
    ).startswith("Updated")


@pytest.mark.parametrize(
    "selector",
    [
        {},
        {"transaction_id": 1, "ext_id": "fixture:payment"},
        {"ext_id": "Fixture:payment"},
        {"ext_id": "fixture:payment "},
        {"ext_id": "payment"},
        {"ext_id": "fixture:missing"},
        {"transaction_id": True},
    ],
)
def test_invalid_selectors_never_write(books, selector):
    revision, txn = inspected(books)
    before = {p: p.read_bytes() for p in books.ledger.journal_dir.rglob("*.journal")}
    assert books.categorize_transaction(
        expected_revision=revision, from_account="equity:unclassified", to_account="expenses:food", **selector
    ).startswith("ERROR:")
    assert books.update_transaction(
        expected_revision=revision, journal_entry=txn["journal_entry"], **selector
    ).startswith("ERROR:")
    assert before == {p: p.read_bytes() for p in before}


@pytest.mark.parametrize("duplicate_tags", [False, True])
def test_external_id_ambiguity_is_refused(tmp_path, duplicate_tags):
    main = tmp_path / "main.journal"
    tags = "    ; ext_id: fixture:duplicate\n"
    entry = "2026-08-01 Purchase\n" + tags + (tags if duplicate_tags else "")
    entry += "    assets:wallet  $-10\n    expenses:food  $10\n\n"
    main.write_text(entry if duplicate_tags else entry + entry)
    tools = AccountingTools(Ledger(main))
    read = json.loads(tools.inspect_transactions())
    assert "ambiguous" in tools.update_transaction(
        ext_id="fixture:duplicate",
        expected_revision=read["revision"],
        journal_entry=read["transactions"][0]["journal_entry"],
    )
    assert main.read_text() == (entry if duplicate_tags else entry + entry)


def test_numeric_edit_cannot_change_a_shadowed_provenance_tag(tmp_path):
    main = tmp_path / "main.journal"
    main.write_text(
        "2026-08-01 Purchase\n    ; ext_id: fixture:first\n    ; ext_id: fixture:last\n"
        "    assets:wallet  $-10\n    expenses:food  $10\n"
    )
    tools = AccountingTools(Ledger(main), JournalWriter(Ledger(main), git_commit=False))
    read = json.loads(tools.inspect_transactions())
    target = read["transactions"][0]
    before = main.read_bytes()
    assert "preserve the ext_id" in tools.update_transaction(
        target["transaction_id"], read["revision"], target["journal_entry"].replace("fixture:first", "fixture:changed")
    )
    assert main.read_bytes() == before


def test_amountless_posting_does_not_hide_other_transactions(tmp_path):
    main = tmp_path / "main.journal"
    main.write_text(
        "2026-08-01 Amountless\n    expenses:empty\n\n2026-08-02 Normal\n    assets:wallet  $-1\n    expenses:food\n"
    )
    txns = json.loads(AccountingTools(Ledger(main)).inspect_transactions())["transactions"]
    assert txns[0]["postings"][0]["amounts"] == [{"amount": "-1", "currency": "$"}]
    assert txns[1]["postings"][0]["amounts"] == []
    assert all(t["postings_error"] is None for t in txns)


@pytest.mark.parametrize("bad_amount", ["1,234.56", "NaN", "Infinity", "1_000", "", "not a number"])
def test_invalid_csv_decimal_never_becomes_a_structured_amount(books, monkeypatch, bad_amount):
    original = books.ledger._csv

    def invalid(*args):
        rows = original(*args)
        rows[0]["amount"] = bad_amount
        return rows

    monkeypatch.setattr(books.ledger, "_csv", invalid)
    txn = json.loads(books.inspect_transactions())["transactions"][0]
    assert txn["postings"] is None and "invalid decimal" in txn["postings_error"]
    assert txn["ext_id"] == "fixture:payment"


def test_categorize_preserves_cash_fees_provenance_and_rejects_stale(books):
    revision, txn = inspected(books)
    result = books.categorize_transaction(txn["transaction_id"], revision, "equity:unclassified", "expenses:food")
    assert not result.startswith("ERROR:"), result
    assert "$100.00" in books.account_balance("expenses:food")
    assert "$1.00" in books.account_balance("expenses:fees")
    assert "-$101.00" in books.account_balance("assets:wallet")
    assert books.ledger.transactions()[0].tags["ext_id"] == "fixture:payment"
    assert "book changed" in books.update_transaction(txn["transaction_id"], revision, txn["journal_entry"])
    assert "checks passed" in books.check_book()


def test_edit_splits_postings_without_duplicate_transaction(books):
    revision, txn = inspected(books)
    entry = txn["journal_entry"]
    lines = [line for line in entry.splitlines() if "equity:unclassified" not in line]
    lines.extend(["    expenses:food  $70", "    expenses:tips  $30"])
    result = books.update_transaction(txn["transaction_id"], revision, "\n".join(lines))
    assert not result.startswith("ERROR:"), result
    assert len(books.ledger.transactions()) == 1
    assert "$70.00" in books.account_balance("expenses:food")
    assert "$30.00" in books.account_balance("expenses:tips")


@pytest.mark.parametrize("change", ["unbalanced", "provenance", "include", "indented_include", "second", "unknown"])
def test_rejected_edits_restore_all_journal_bytes(books, change):
    revision, txn = inspected(books)
    entry = txn["journal_entry"]
    if change == "unbalanced":
        entry = entry.replace("$100.00", "$99.00")
    elif change == "provenance":
        entry = entry.replace("fixture:payment", "fixture:changed")
    elif change == "include":
        entry += "\ninclude /tmp/outside.journal\n"
    elif change == "indented_include":
        entry += "\n    include /tmp/outside.journal\n"
    elif change == "second":
        entry += "\n2026-08-02 Another\n    assets:wallet  $1\n    expenses:food\n"
    elif change == "unknown":
        entry = entry.replace("equity:unclassified", "expenses:unknown")
    before = {p: p.read_bytes() for p in books.ledger.journal_dir.rglob("*.journal")}
    result = books.update_transaction(txn["transaction_id"], revision, entry)
    assert result.startswith("ERROR:"), result
    assert before == {p: p.read_bytes() for p in before}


def test_concurrent_edits_only_one_wins(books):
    revision, txn = inspected(books)

    def edit(category):
        return books.categorize_transaction(txn["transaction_id"], revision, "equity:unclassified", category)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(edit, ["expenses:food", "expenses:tips"]))
    assert sum(result.startswith("Updated") for result in results) == 1
    assert sum("book changed" in result for result in results) == 1


def test_revision_from_other_book_cannot_edit(books, tmp_path):
    revision, txn = inspected(books)
    other = tmp_path / "other"
    other.mkdir()
    main = layout.init_journal_dir(other)
    tools = AccountingTools(Ledger(main))
    assert "book changed" in tools.update_transaction(txn["transaction_id"], revision, txn["journal_entry"])


def test_categorize_keeps_exact_msats_and_interior_account_punctuation(books):
    account = "assets:wallet:401(k)"
    books.add_account(account)
    result = books.import_transaction(
        "2026-08-02",
        "Synthetic msat",
        [
            {"account": account, "amount": "-1001", "currency": "msat"},
            {"account": "expenses:fees", "amount": "1", "currency": "msat"},
            {"account": "equity:unclassified", "amount": "1000", "currency": "msat"},
        ],
        "fixture:msat",
    )
    assert not result.startswith("ERROR:"), result
    details = json.loads(books.inspect_transactions("Synthetic msat"))
    txn = details["transactions"][0]
    result = books.categorize_transaction(
        txn["transaction_id"], details["revision"], "equity:unclassified", "expenses:tips"
    )
    assert not result.startswith("ERROR:"), result
    after = json.loads(books.inspect_transactions("Synthetic msat"))["transactions"][0]["journal_entry"]
    assert "0.00000000001 BTC" in after and "-0.00000001001 BTC" in after
    assert account in after and "fixture:msat" in after


@pytest.mark.parametrize("operator", ["=", "==", "=*", "==*"])
def test_edit_cannot_introduce_a_balance_assertion(books, operator):
    revision, txn = inspected(books)
    entry = txn["journal_entry"].replace("$-101.00", f"$-101.00 {operator} $-101.00")
    before = {p: p.read_bytes() for p in books.ledger.journal_dir.rglob("*.journal")}
    result = books.update_transaction(txn["transaction_id"], revision, entry)
    assert "preserve existing balance assertions" in result, result
    assert before == {p: p.read_bytes() for p in before}
    # A rejected assertion must not poison subsequent earlier-dated imports.
    assert books.add_transaction("2026-07-01", "Earlier payment", 1, "assets:wallet", "expenses:food").startswith(
        "Recorded:"
    )


def test_unterminated_final_entry_can_be_inspected_and_edited(tmp_path):
    main = tmp_path / "main.journal"
    main.write_text("2026-08-01 Synthetic payment\n    assets:wallet  $-10\n    expenses:food  $10")
    tools = AccountingTools(Ledger(main), JournalWriter(Ledger(main), git_commit=False))
    revision, txn = inspected(tools)
    assert txn["journal_entry"].endswith("expenses:food  $10")
    assert tools.update_transaction(
        txn["transaction_id"], revision, txn["journal_entry"].replace("Synthetic payment", "Corrected payment")
    ).startswith("Updated")
    assert "Corrected payment" in tools.inspect_transactions()
    assert "checks passed" in tools.check_book()


def test_repeated_edits_preserve_assertions_and_blank_line_count(tmp_path):
    main = tmp_path / "main.journal"
    main.write_text(
        "2026-08-01 Synthetic payment\n    assets:wallet  $10\n    equity:opening  $-10\n\n"
        "2026-08-02 Existing assertion\n    assets:wallet  $0 = $10\n    equity:opening  $0\n\n"
    )
    tools = AccountingTools(Ledger(main), JournalWriter(Ledger(main), git_commit=False))
    for suffix in (" one", " two", " three"):
        revision, txn = inspected(tools)
        entry = txn["journal_entry"].replace("Synthetic payment", "Synthetic payment" + suffix)
        assert tools.update_transaction(txn["transaction_id"], revision, entry).startswith("Updated")
        assert main.read_text().count("\n\n") == 2
    details = json.loads(tools.inspect_transactions("Existing assertion"))
    txn = details["transactions"][0]
    assert tools.update_transaction(
        txn["transaction_id"], details["revision"], txn["journal_entry"].replace("Existing assertion", "Same assertion")
    ).startswith("Updated")
    details = json.loads(tools.inspect_transactions("Same assertion"))
    txn = details["transactions"][0]
    before = main.read_bytes()
    assert "preserve existing balance assertions" in tools.update_transaction(
        txn["transaction_id"], details["revision"], txn["journal_entry"].replace(" = $10", "")
    )
    assert main.read_bytes() == before
    assert "preserve existing balance assertions" in tools.update_transaction(
        txn["transaction_id"],
        details["revision"],
        txn["journal_entry"].replace("$0 = $10", "$0 = $10  ; date:2026-08-03"),
    )
    assert main.read_bytes() == before


@pytest.mark.parametrize("multi_file", [False, True])
def test_ensure_account_creates_and_categorizes_in_one_commit(tmp_path, multi_file, monkeypatch):
    main = layout.init_journal_dir(tmp_path) if multi_file else tmp_path / "book.journal"
    if not multi_file:
        main.write_text("")
    ledger = Ledger(main)
    tools = AccountingTools(ledger, JournalWriter(ledger, git_commit=False))
    tools.add_account("assets:wallet")
    tools.add_account("equity:unclassified")
    tools.import_transaction(
        "2026-08-01",
        "Ensure fixture",
        [
            {"account": "assets:wallet", "amount": "-10", "currency": "USD"},
            {"account": "equity:unclassified", "amount": "10", "currency": "USD"},
        ],
        "fixture:ensure",
    )
    before = json.loads(tools.inspect_transactions())
    commits = []
    tools.writer.git_commit = True
    monkeypatch.setattr(tools.writer, "_git_commit", lambda message: commits.append(message))
    args = dict(
        ext_id="fixture:ensure",
        expected_revision=before["revision"],
        from_account="equity:unclassified",
        to_account="expenses:new",
    )
    assert "does not exist" in tools.categorize_transaction(**args)
    assert tools.categorize_transaction(**args, ensure_account=True).startswith("Updated")
    assert len(commits) == 1
    assert ledger.account_names(declared_only=True).count("expenses:new") == 1
    after = json.loads(tools.inspect_transactions())
    assert after["total"] == 1
    assert after["transactions"][0]["journal_entry"] == before["transactions"][0]["journal_entry"].replace(
        "equity:unclassified", "expenses:new"
    )
    assert "expenses:new" in tools.list_accounts()
    # Reuse an existing destination without duplicating its declaration.
    result = tools.categorize_transaction(
        ext_id="fixture:ensure",
        expected_revision=after["revision"],
        from_account="expenses:new",
        to_account="expenses:new",
        ensure_account=True,
    )
    assert result.startswith("Updated")
    assert ledger.account_names(declared_only=True).count("expenses:new") == 1


@pytest.mark.parametrize("mode", ["stale", "missing_source", "hledger_failure"])
def test_ensure_account_failed_edit_leaves_no_declaration(books, monkeypatch, mode):
    from tally_core.models import LedgerError

    revision, _ = inspected(books)
    original = {p: p.read_bytes() for p in books.ledger.journal_dir.rglob("*.journal")}
    if mode == "hledger_failure":

        def fail(*args, **kwargs):
            raise LedgerError("synthetic validation failure")

        monkeypatch.setattr(books.ledger, "check", fail)
    result = books.categorize_transaction(
        ext_id="fixture:payment",
        expected_revision="stale" if mode == "stale" else revision,
        from_account="missing" if mode == "missing_source" else "equity:unclassified",
        to_account="expenses:new",
        ensure_account=True,
    )
    assert result.startswith("ERROR:"), result
    assert {p: p.read_bytes() for p in books.ledger.journal_dir.rglob("*.journal")} == original
    assert "expenses:new" not in books.ledger.account_names(declared_only=True)


@pytest.mark.parametrize(
    "account",
    [
        "wrong:root",
        "expenses:new\ninclude outside",
        "expenses:a;tag",
        "expenses:a  1 USD",
        "expenses::empty",
        "expenses:(virtual)",
    ],
)
def test_ensure_account_reuses_declaration_validation(books, account):
    revision, _ = inspected(books)
    result = books.categorize_transaction(
        ext_id="fixture:payment",
        expected_revision=revision,
        from_account="equity:unclassified",
        to_account=account,
        ensure_account=True,
    )
    assert result.startswith("ERROR:")
    assert inspected(books)[0] == revision


@pytest.mark.parametrize("value", ["false", 1, None])
def test_ensure_account_requires_boolean(books, value):
    revision, _ = inspected(books)
    result = books.categorize_transaction(
        ext_id="fixture:payment",
        expected_revision=revision,
        from_account="equity:unclassified",
        to_account="expenses:new",
        ensure_account=value,
    )
    assert "must be a boolean" in result
    assert inspected(books)[0] == revision


@pytest.mark.parametrize(
    ("omit", "named"),
    [
        (["from_account"], ["from_account"]),
        (["expected_revision"], ["expected_revision"]),
        (["from_account", "expected_revision"], ["expected_revision", "from_account"]),
    ],
)
def test_categorize_refuses_omitted_arguments_by_name_without_writing(tmp_path, omit, named):
    main = tmp_path / "main.journal"
    main.write_text(
        "account expenses:food\n\n2026-08-01 Amazon\n    expenses:household  $67.99\n    liabilities:visa\n"
    )
    ledger = Ledger(main)
    tools = AccountingTools(ledger, JournalWriter(ledger, git_commit=False))
    inspected = json.loads(tools.inspect_transactions())
    args = {
        "transaction_id": inspected["transactions"][0]["transaction_id"],
        "expected_revision": inspected["revision"],
        "from_account": "expenses:household",
        "to_account": "expenses:food",
    }
    before = main.read_text()

    result = tools.categorize_transaction(**{key: value for key, value in args.items() if key not in omit})

    assert result.startswith("ERROR: categorize_transaction needs " + " and ".join(named))
    assert "book changed" not in result and "hledger" not in result
    assert main.read_text() == before
    for blank in ("", "  "):
        for name in omit:
            assert "needs" in tools.categorize_transaction(**{**args, name: blank})
    assert main.read_text() == before
    assert tools.categorize_transaction(**args).startswith("Updated")


def test_update_refuses_omitted_revision_by_name_without_writing(tmp_path):
    main = tmp_path / "main.journal"
    main.write_text("2026-08-01 Amazon\n    expenses:household  $67.99\n    liabilities:visa\n")
    ledger = Ledger(main)
    tools = AccountingTools(ledger, JournalWriter(ledger, git_commit=False))
    before = main.read_text()

    result = tools.update_transaction(
        transaction_id=json.loads(tools.inspect_transactions())["transactions"][0]["transaction_id"],
        journal_entry="2026-08-01 Amazon\n    expenses:household  67.99 USD\n    liabilities:visa\n",
    )

    assert "expected_revision is required" in result and "book changed" not in result
    assert main.read_text() == before


def categorize_on(tmp_path, postings, from_account, to_account):
    main = tmp_path / "main.journal"
    main.write_text(f"account {to_account}\n\n2026-08-01 Amazon\n{postings}")
    ledger = Ledger(main)
    tools = AccountingTools(ledger, JournalWriter(ledger, git_commit=False))
    inspected = json.loads(tools.inspect_transactions())
    return main, tools.categorize_transaction(
        transaction_id=inspected["transactions"][0]["transaction_id"],
        expected_revision=inspected["revision"],
        from_account=from_account,
        to_account=to_account,
    )


@pytest.mark.parametrize(
    "postings",
    [
        "    expenses:household  $67.99\n    liabilities:visa\n",
        "    equity:unclassified  $67.99\n    assets:checking\n",
        # More than two postings: the split categories do not stand in for the card.
        "    expenses:household  $40\n    expenses:fees  $27.99\n    liabilities:visa\n",
        # The same account twice is still one real leg.
        "    expenses:household  $67.99\n    liabilities:visa  $-60\n    liabilities:visa\n",
        # A zero, virtual or self-cancelling posting records no money, so it does not stand in for the card.
        "    expenses:household  $67.99\n    assets:checking  $0\n    liabilities:visa\n",
        "    expenses:household  $67.99\n    (assets:budget)  $67.99\n    liabilities:visa\n",
        "    expenses:household  $67.99\n    [assets:budget]  $5\n    [assets:other]  $-5\n    liabilities:visa\n",
        "    expenses:household  $67.99\n    assets:checking  $5\n    assets:checking  $-5\n    liabilities:visa\n",
    ],
)
def test_categorize_refuses_erasing_the_only_real_leg(tmp_path, postings):
    source = postings.splitlines()[-1].strip()
    main, result = categorize_on(tmp_path, postings, source, "expenses:food")
    assert result.startswith(f"ERROR: {source} is this transaction's only assets or liabilities account")
    assert f": use {postings.split()[0]}" in result or f"or {postings.split()[0]}" in result
    assert postings in main.read_text()


def test_categorize_refuses_erasing_a_capitalized_real_leg(tmp_path):
    postings = "    expenses:household  $67.99\n    Liabilities:visa\n"
    main, result = categorize_on(tmp_path, postings, "Liabilities:visa", "expenses:food")
    assert "only assets or liabilities account" in result
    assert postings in main.read_text()


def test_categorize_one_account_conversion_names_no_alternative(tmp_path):
    postings = "    assets:wallet  1 AAPL @ $2\n    assets:wallet  $-2\n"
    main, result = categorize_on(tmp_path, postings, "assets:wallet", "expenses:food")
    assert "only assets or liabilities account" in result and "use" not in result.split("came from")[-1]
    assert postings in main.read_text()


def test_categorize_moves_a_real_account_whose_postings_cancel(tmp_path):
    postings = "    liabilities:visa  $5\n    liabilities:visa  $-5\n"
    main, result = categorize_on(tmp_path, postings, "liabilities:visa", "expenses:food")
    assert result.startswith("Updated")
    assert "liabilities:visa" not in main.read_text()


@pytest.mark.parametrize(
    "source", [" liabilities:visa", "liabilities:visa ", "\tliabilities:visa", "* liabilities:visa"]
)
def test_categorize_padded_or_marked_source_cannot_dodge_the_real_leg_guard(tmp_path, source):
    postings = "    expenses:household  $67.99\n    liabilities:visa\n"
    main, result = categorize_on(tmp_path, postings, source, "expenses:food")
    assert result.startswith("ERROR:")
    assert postings in main.read_text()


def test_categorize_accepts_a_padded_source_that_keeps_the_real_leg(tmp_path):
    postings = "    expenses:household  $67.99\n    liabilities:visa\n"
    main, result = categorize_on(tmp_path, postings, " expenses:household ", "expenses:food")
    assert result.startswith("Updated")
    assert "    expenses:food" in main.read_text()


@pytest.mark.parametrize(
    ("postings", "source", "destination"),
    [
        # The usual move: the real leg stays.
        ("    expenses:household  $67.99\n    liabilities:visa\n", "expenses:household", "expenses:food"),
        # A purchase wrongly capitalized: another real leg still records the money.
        ("    assets:equipment  $67.99\n    assets:checking\n", "assets:equipment", "expenses:food"),
        # The wrong card: the destination is still a real account.
        ("    expenses:household  $67.99\n    liabilities:visa\n", "liabilities:visa", "liabilities:amex"),
        # More than two postings: one split category, or the uncategorized leg beside a fee.
        (
            "    expenses:household  $40\n    expenses:fees  $27.99\n    liabilities:visa\n",
            "expenses:household",
            "expenses:food",
        ),
        (
            "    equity:unclassified  $65\n    expenses:fees  $2.99\n    assets:checking\n",
            "equity:unclassified",
            "expenses:food",
        ),
        # Paid from two real accounts: either one can move while the other records the money.
        (
            "    expenses:household  $67.99\n    assets:checking  $-60\n    liabilities:visa\n",
            "assets:checking",
            "expenses:food",
        ),
        # A zero posting is not what the guard protects, and moving it leaves the card.
        (
            "    expenses:household  $67.99\n    assets:checking  $0\n    liabilities:visa\n",
            "assets:checking",
            "expenses:food",
        ),
        # An income correction keeps the deposit.
        ("    assets:checking  $100\n    income:salary\n", "income:salary", "income:other"),
    ],
)
def test_categorize_allows_moves_that_keep_a_real_leg(tmp_path, postings, source, destination):
    main, result = categorize_on(tmp_path, postings, source, destination)
    assert result.startswith("Updated")
    assert f"    {destination}" in main.read_text()


def discovery(tools, query, **kwargs):
    return json.loads(tools.inspect_transactions(query, **kwargs))


def test_zero_row_query_joining_account_date_and_text_names_each_part(books):
    result = discovery(books, "Imaginary merchant from assets:wallet on 2026-08-09")
    assert result["total"] == 0 and result["transactions"] == []
    feedback = result["discovery_feedback"]
    assert feedback["kind"] == "combined_query"
    assert feedback["accounts"] == ["assets:wallet"]
    assert feedback["dates"] == ["2026-08-09"]
    assert feedback["text"] == ["Imaginary merchant"]
    assert "one description or account at a time" in feedback["next"]


@pytest.mark.parametrize(
    "query, parts",
    [
        ("ASSETS:WALLET Imaginary", (["ASSETS:WALLET"], [], ["Imaginary"])),
        ("Imaginary, assets:wallet.", (["assets:wallet"], [], ["Imaginary"])),
        ("Synthetic payment 2026-08-09", ([], ["2026-08-09"], ["Synthetic payment"])),
        ("assets:wallet 2026-08-09", (["assets:wallet"], ["2026-08-09"], [])),
        ("assets:wallet expenses:fees", (["assets:wallet", "expenses:fees"], [], [])),
        ("assets:wallet on Imaginary", (["assets:wallet"], [], ["Imaginary"])),
    ],
)
def test_combined_query_parts(books, query, parts):
    feedback = discovery(books, query)["discovery_feedback"]
    assert (feedback["accounts"], feedback["dates"], feedback["text"]) == parts


@pytest.mark.parametrize(
    "query",
    [
        "Imaginary merchant",  # free text, spaces and all
        "Refund: order 12",  # punctuation is not a path
        "assets:nope Imaginary",  # an account this book does not have
        "assets:wallet-old Imaginary",  # a known path inside a longer token
        "old-assets:wallet Imaginary",  # the same, from the other side
        "assets Imaginary",  # a top-level name is an ordinary word
        "2026-08-09",  # one part has nothing to split
        "fixture:missing",  # an ID-shaped query
    ],
)
def test_zero_row_literal_queries_get_no_feedback(books, query):
    result = discovery(books, query)
    assert result["total"] == 0 and "discovery_feedback" not in result


@pytest.fixture
def punctuated_books(tmp_path):
    main = layout.init_journal_dir(tmp_path)
    ledger = Ledger(main)
    writer = JournalWriter(ledger, git_commit=False)
    # Listed shortest first, so neither posting order nor the alphabet can favour the longer name.
    for account in ("assets:bank", "assets:bank savings", "assets:bank.savings", "assets:bank/checking"):
        writer.declare_accounts([account])
        writer.append_transaction("2026-08-01", "Deposit", [(account, "$10"), ("equity:unclassified", "$-10")])
    return AccountingTools(ledger, writer)


@pytest.mark.parametrize("account", ["assets:bank savings", "assets:bank.savings", "assets:bank/checking"])
def test_a_longer_known_account_is_named_whole(punctuated_books, account):
    feedback = discovery(punctuated_books, f"{account} 2026-09-01")["discovery_feedback"]
    assert (feedback["accounts"], feedback["dates"], feedback["text"]) == ([account], ["2026-09-01"], [])


@pytest.mark.parametrize(
    "query",
    [
        "assets:bank.unknown",  # the known path is only the start of a dotted token
        "assets:bank/unknown",  # the same, slashed
        "unknown.assets:bank",  # and from the other side
        "unknown/assets:bank",
    ],
)
def test_a_known_path_inside_a_dotted_or_slashed_token_gets_no_feedback(punctuated_books, query):
    result = discovery(punctuated_books, query)
    assert result["total"] == 0 and "discovery_feedback" not in result


def test_sentence_punctuation_still_ends_a_known_path(punctuated_books):
    feedback = discovery(punctuated_books, "Imaginary from assets:bank. Then more")["discovery_feedback"]
    assert feedback["accounts"] == ["assets:bank"]
    assert feedback["text"] == ["Imaginary", "Then more"]


def test_a_combined_literal_that_matches_is_left_alone(tmp_path):
    main = layout.init_journal_dir(tmp_path)
    ledger = Ledger(main)
    tools = AccountingTools(ledger, JournalWriter(ledger, git_commit=False))
    tools.add_account("assets:wallet")
    tools.add_transaction("2026-08-01", "Move to assets:wallet 2026-08-01", 5, "assets:wallet", "equity:unclassified")
    result = discovery(tools, "to assets:wallet 2026-08-01")
    assert result["total"] == 1 and "discovery_feedback" not in result


def test_a_partial_page_says_absence_is_not_shown_and_the_last_page_does_not(tmp_path):
    main = layout.init_journal_dir(tmp_path)
    ledger = Ledger(main)
    tools = AccountingTools(ledger, JournalWriter(ledger, git_commit=False))
    tools.add_account("assets:wallet")
    tools.add_transaction("2026-08-02", "Older target", 5, "assets:wallet", "equity:unclassified")
    tools.add_transaction("2026-08-03", "Newer row", 5, "assets:wallet", "equity:unclassified")
    tools.add_transaction("2026-08-04", "Newest row", 5, "assets:wallet", "equity:unclassified")

    first = discovery(tools, "assets:wallet", limit=1)
    assert [t["description"] for t in first["transactions"]] == ["Newest row"]
    assert first["has_more"] is True and first["discovery_feedback"]["kind"] == "more_matches"
    assert first["discovery_feedback"]["next"].startswith("2 more matches")
    second = discovery(tools, "assets:wallet", limit=1, offset=1, expected_revision=first["revision"])
    assert second["discovery_feedback"]["next"].startswith("1 more match is")
    last = discovery(tools, "assets:wallet", limit=1, offset=2, expected_revision=first["revision"])
    assert [t["description"] for t in last["transactions"]] == ["Older target"]
    assert last["has_more"] is False and "discovery_feedback" not in last
    everything = discovery(tools, "assets:wallet")
    assert everything["total"] == 3 and "discovery_feedback" not in everything
    assert [t["description"] for t in discovery(tools, "", limit=1)["transactions"]] == ["Newest row"]


def test_exact_id_page_with_more_rows_gets_no_discovery_feedback(tmp_path):
    main = layout.init_journal_dir(tmp_path)
    ledger = Ledger(main)
    writer = JournalWriter(ledger, git_commit=False)
    tools = AccountingTools(ledger, writer)
    tools.add_account("assets:wallet")
    for day in ("2026-08-01", "2026-08-02"):
        writer.append_transaction(
            day, "Repeated", [("assets:wallet", "$5"), ("equity:unclassified", "$-5")], tags={"ext_id": "bank:same"}
        )
    page = json.loads(tools.inspect_transactions(ext_id="bank:same", limit=1))
    assert page["has_more"] is True and "discovery_feedback" not in page


def test_exact_id_lookup_never_gets_discovery_feedback(books):
    missing = json.loads(books.inspect_transactions(ext_id="assets:wallet 2026-08-09"))
    assert missing["total"] == 0 and "discovery_feedback" not in missing
    found = json.loads(books.inspect_transactions(ext_id="fixture:payment"))
    assert found["total"] == 1 and "discovery_feedback" not in found
