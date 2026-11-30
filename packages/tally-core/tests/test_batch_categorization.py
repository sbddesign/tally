import json

import pytest
from tally_core import AccountingTools, Ledger, layout
from tally_core.models import LedgerError
from tally_core.writer import Append, JournalWriter


@pytest.fixture(params=[False, True], ids=["single", "multi"])
def book(tmp_path, request):
    main = layout.init_journal_dir(tmp_path) if request.param else tmp_path / "book.journal"
    if not request.param:
        main.write_text("")
    writer = JournalWriter(Ledger(main), git_commit=False)
    tools = AccountingTools(writer.ledger, writer)
    writer.declare_accounts(["assets:wallet", "equity:unclassified", "expenses:old"])
    entries = "\n".join(
        f"2026-08-01 Purchase {i}\n    ; ext_id: fixture:{i}\n    ; desc: original, descriptor {i}\n"
        "    assets:wallet  $-10\n    equity:unclassified  $10\n"
        for i in range(116)
    )
    writer.commit([Append(writer.target_file("manual", "2026-08-01"), entries)])
    return tools


def read(tools):
    return json.loads(tools.inspect_transactions(limit=100))


def state(tools):
    return {p: p.read_bytes() for p in tools.ledger.journal_dir.rglob("*.journal")}


def test_batch_116_items_one_check_one_commit_and_retry(book, monkeypatch):
    before = read(book)
    calls = []
    original = book.ledger.run

    def traced(*args, **kwargs):
        calls.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(book.ledger, "run", traced)
    commits = []
    book.writer.git_commit = True
    monkeypatch.setattr(book.writer, "_git_commit", lambda message: commits.append(message))
    items = [{"ext_id": f"fixture:{i}", "to_account": "expenses:new"} for i in range(116)]
    report = json.loads(book.categorize_many(items, before["revision"], ensure_accounts=True))
    assert {r["status"] for r in report["results"]} == {"applied"}
    assert len(report["results"]) == 116
    assert sum(c[0] == "check" for c in calls) == 1
    assert sum(c[:3] == ("print", "-O", "json") for c in calls) == 2
    assert len(commits) == 1 and commits[0].startswith("tally: categorize 116 transactions (fixture:0")
    assert len(commits[0]) < 240 and "more IDs in journal diff" in commits[0]
    after = read(book)
    assert after["revision"] == report["revision"] != before["revision"]
    assert after["total"] == 116
    for old, new in zip(before["transactions"], after["transactions"], strict=True):
        assert new["journal_entry"] == old["journal_entry"].replace("equity:unclassified", "expenses:new")
    assert book.ledger.account_names(declared_only=True).count("expenses:new") == 1
    saved = state(book)
    retry = json.loads(book.categorize_many(items, report["revision"], ensure_accounts=True))
    assert {r["status"] for r in retry["results"]} == {"skipped_already_satisfied"}
    assert retry["revision"] == report["revision"]
    assert state(book) == saved and len(commits) == 1


def test_batch_reports_invalid_items_without_dropping_valid_ones(book):
    before = read(book)
    report = json.loads(
        book.categorize_many(
            [
                {"ext_id": "fixture:0", "to_account": "expenses:old"},
                {"ext_id": "fixture:missing", "to_account": "expenses:old"},
                {"ext_id": "fixture:1", "to_account": "expenses:missing"},
                {"ext_id": "fixture:2", "from_account": "expenses:absent", "to_account": "expenses:old"},
                {"ext_id": "fixture:3", "to_account": "expenses:old", "typo": True},
            ],
            before["revision"],
        )
    )
    assert [r["status"] for r in report["results"]] == ["applied", "rejected", "rejected", "rejected", "rejected"]
    assert all(r["reason"] for r in report["results"][1:])
    assert "expenses:missing" not in book.ledger.account_names(declared_only=True)
    assert "expenses:old" in json.loads(book.inspect_transactions("fixture:0"))["transactions"][0]["journal_entry"]


def test_batch_rolls_back_all_proposed_items_and_new_accounts(book, monkeypatch):
    revision = read(book)["revision"]
    saved = state(book)

    def fail(*args, **kwargs):
        raise LedgerError("synthetic hledger failure")

    monkeypatch.setattr(book.ledger, "check", fail)
    report = json.loads(
        book.categorize_many(
            [
                {"ext_id": "fixture:0", "to_account": "expenses:new"},
                {"ext_id": "fixture:1", "to_account": "expenses:other"},
                {"ext_id": "fixture:absent", "to_account": "expenses:new"},
            ],
            revision,
            ensure_accounts=True,
        )
    )
    assert [r["status"] for r in report["results"]] == ["rolled_back", "rolled_back", "rejected"]
    assert report["revision"] == revision and state(book) == saved


def test_batch_stale_revision_and_unmet_retry_do_not_write(book):
    revision = read(book)["revision"]
    items = [{"ext_id": "fixture:0", "to_account": "expenses:old"}]
    assert "book changed" in book.categorize_many(items, "stale")
    assert read(book)["revision"] == revision
    result = json.loads(
        book.categorize_many(
            [
                {"ext_id": "fixture:0", "from_account": "expenses:missing", "to_account": "expenses:old"},
            ],
            revision,
        )
    )
    assert result["results"][0]["status"] == "rejected"
    assert result["revision"] == revision


@pytest.mark.parametrize(
    "items", [[], [{}], [None], [{"ext_id": "same"}, {"ext_id": "same"}], [{"ext_id": str(i)} for i in range(201)]]
)
def test_batch_rejects_malformed_requests_before_lock(book, monkeypatch, items):
    def no_lock(*args, **kwargs):
        raise AssertionError("invalid request must not acquire a lock")

    monkeypatch.setattr(book.writer, "batch", no_lock)
    assert book.categorize_many(items, "irrelevant").startswith("ERROR:")


def test_batch_preserves_balance_assertions_when_categorization_would_move_one(tmp_path):
    main = tmp_path / "book.journal"
    main.write_text(
        "2026-08-01 Asserted\n    ; ext_id: fixture:asserted\n    assets:wallet  $-10\n    equity:unclassified  $10 = $10\n"
    )
    tools = AccountingTools(Ledger(main), JournalWriter(Ledger(main), git_commit=False))
    revision = read(tools)["revision"]
    saved = state(tools)
    result = json.loads(
        tools.categorize_many([{"ext_id": "fixture:asserted", "to_account": "expenses:new"}], revision, True)
    )
    assert result["results"][0]["status"] == "rolled_back"
    assert result["revision"] == revision and state(tools) == saved


@pytest.mark.parametrize("identity", ["fixture:nope\n\ntally: declare evil\n", "fixture:with space", "a" * 257])
def test_batch_rejects_invalid_audit_identity_before_lock(book, monkeypatch, identity):
    def no_lock(*args, **kwargs):
        raise AssertionError("invalid external ID must not take the lock")

    monkeypatch.setattr(book.writer, "batch", no_lock)
    assert book.categorize_many([{"ext_id": identity, "to_account": "expenses:old"}], "unused").startswith("ERROR:")


def test_batch_commit_summary_only_names_applied_items(book, monkeypatch):
    revision = read(book)["revision"]
    commits = []
    book.writer.git_commit = True
    monkeypatch.setattr(book.writer, "_git_commit", lambda message: commits.append(message))
    report = json.loads(
        book.categorize_many(
            [
                {"ext_id": "fixture:0", "to_account": "expenses:old"},
                {"ext_id": "fixture:missing", "to_account": "expenses:old"},
            ],
            revision,
        )
    )
    assert [r["status"] for r in report["results"]] == ["applied", "rejected"]
    assert commits == ["tally: categorize 1 transactions (fixture:0)"]


def test_batch_rejects_erasing_the_only_real_leg_and_applies_the_rest(book):
    before = state(book)
    report = json.loads(
        book.categorize_many(
            [
                {"ext_id": "fixture:0", "from_account": "assets:wallet", "to_account": "expenses:old"},
                {"ext_id": "fixture:1", "to_account": "expenses:old"},
            ],
            read(book)["revision"],
        )
    )
    assert [r["status"] for r in report["results"]] == ["rejected", "applied"]
    assert "only assets or liabilities account" in report["results"][0]["reason"]
    assert state(book) != before
    entry = json.loads(book.inspect_transactions(ext_id="fixture:0"))["transactions"][0]["journal_entry"]
    assert "assets:wallet" in entry and "equity:unclassified" in entry


@pytest.mark.parametrize("stand_in", ["assets:checking  $0", "(assets:budget)  $10"])
def test_batch_zero_or_virtual_posting_does_not_stand_in_for_the_real_leg(tmp_path, stand_in):
    main = tmp_path / "book.journal"
    entry = (
        f"2026-08-01 Laptop\n    ; ext_id: fixture:laptop\n    expenses:gear  $10\n    {stand_in}\n    assets:wallet\n"
    )
    main.write_text(f"account expenses:old\n\n{entry}")
    writer = JournalWriter(Ledger(main), git_commit=False)
    tools = AccountingTools(writer.ledger, writer)
    report = json.loads(
        tools.categorize_many(
            [{"ext_id": "fixture:laptop", "from_account": "assets:wallet", "to_account": "expenses:old"}],
            read(tools)["revision"],
        )
    )
    assert [r["status"] for r in report["results"]] == ["rejected"]
    assert "only assets or liabilities account" in report["results"][0]["reason"]
    assert entry in main.read_text()


def test_batch_allows_moving_one_of_two_real_legs(tmp_path):
    main = tmp_path / "book.journal"
    main.write_text(
        "account expenses:old\n\n2026-08-01 Laptop\n    ; ext_id: fixture:laptop\n"
        "    assets:equipment  $10\n    assets:wallet\n"
    )
    writer = JournalWriter(Ledger(main), git_commit=False)
    tools = AccountingTools(writer.ledger, writer)
    report = json.loads(
        tools.categorize_many(
            [{"ext_id": "fixture:laptop", "from_account": "assets:equipment", "to_account": "expenses:old"}],
            read(tools)["revision"],
        )
    )
    assert [r["status"] for r in report["results"]] == ["applied"]
