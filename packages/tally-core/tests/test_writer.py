"""JournalWriter: multi-file layout, include maintenance, rollback, git."""

import datetime as dt
import json
import os
import subprocess
import threading
import time

import pytest
from tally_core import layout
from tally_core.ledger import Ledger
from tally_core.models import LedgerError
from tally_core.tools import AccountingTools
from tally_core.writer import Append, JournalWriter, Replace, format_transaction

TODAY = dt.date(2026, 8, 22)


@pytest.fixture
def books(tmp_path):
    main = layout.init_journal_dir(tmp_path)
    (tmp_path / layout.ACCOUNTS).write_text(
        layout.DEFAULT_ACCOUNTS + "account assets:bank:checking\naccount expenses:groceries\n"
    )
    return Ledger(main, today=TODAY)


def test_init_is_idempotent(tmp_path):
    a = layout.init_journal_dir(tmp_path)
    (tmp_path / layout.ACCOUNTS).write_text("account assets:x\n")
    b = layout.init_journal_dir(tmp_path)
    assert a == b and (tmp_path / layout.ACCOUNTS).read_text() == "account assets:x\n"


def test_manual_append_creates_file_and_include(books):
    w = JournalWriter(books, git_commit=False)
    block, res = w.append_transaction(
        "2026-08-20", "Kroger", [("expenses:groceries", "$12.00"), ("assets:bank:checking", "$-12.00")]
    )
    assert res.files == ["manual/2026-08.journal"]
    assert "include manual/2026-08.journal" in books.journal.read_text()
    assert (books.journal_dir / "manual/2026-08.journal").read_text() == block
    assert books.total("expenses") == 12.0
    # second append in the same month: no duplicate include
    w.append_transaction("2026-08-21", "Kroger", [("expenses:groceries", "$1.00"), ("assets:bank:checking", "$-1.00")])
    assert books.journal.read_text().count("include manual/2026-08.journal") == 1
    assert books.total("expenses") == 13.0


def test_read_tools_wait_until_new_include_is_written(books, monkeypatch):
    writer = JournalWriter(books, git_commit=False)
    tools = AccountingTools(books, writer)
    include_written = threading.Event()
    continue_write = threading.Event()
    original_add_include = writer._add_include

    def pause_after_include(main, relpath):
        original_add_include(main, relpath)
        include_written.set()
        assert continue_write.wait(5), "writer was not released"

    monkeypatch.setattr(writer, "_add_include", pause_after_include)
    block = format_transaction(
        "2026-08-20", "Kroger", [("expenses:groceries", "$12.00"), ("assets:bank:checking", "$-12.00")]
    )
    write_errors = []

    def write():
        try:
            writer.commit([Append("imports/manual/2026-08.journal", block)])
        except Exception as error:
            write_errors.append(error)

    thread = threading.Thread(target=write)
    readers = []
    thread.start()
    try:
        assert include_written.wait(5)
        assert not (books.journal_dir / "imports/manual/2026-08.journal").exists()
        results = {}
        started = {name: threading.Event() for name in ("check", "accounts")}

        def read(name, call):
            started[name].set()
            results[name] = call()

        readers = [
            threading.Thread(target=read, args=("check", tools.check_book)),
            threading.Thread(target=read, args=("accounts", tools.list_accounts)),
        ]
        for reader in readers:
            reader.start()
        assert all(event.wait(5) for event in started.values())
        for reader in readers:
            reader.join(0.3)
            assert reader.is_alive(), "read returned before the batch completed"
        assert not results
    finally:
        continue_write.set()
        thread.join(5)
        for reader in readers:
            reader.join(5)
    assert not thread.is_alive() and not write_errors
    assert all(not reader.is_alive() for reader in readers)
    assert results["check"] == "Book checks passed: balanced transactions and balance assertions are valid."
    assert "expenses:groceries:" in results["accounts"] and "$12.00" in results["accounts"]


def test_long_account_names_keep_two_spaces_before_the_amount(books):
    """hledger treats a single space as part of the account name: an account of 40+ characters used to land one
    space from its amount and the posting was read as amount-less ("more than one real posting with no amount")."""
    short, exact, long = "assets:bank:checking", "assets:retirement:roth401k:workplaceplan", "a" * 60
    assert len(exact) == 40
    text = format_transaction("2026-08-20", "Pay", [(exact, "$492.30"), (long, "$1.00"), (short, "$-493.30")])
    assert f"    {exact}  $492.30\n" in text and f"    {long}  $1.00\n" in text
    assert f"    {short:<40} $-493.30\n" in text  # the usual names still line up in the same column as before
    with (books.journal_dir / layout.ACCOUNTS).open("a") as f:
        f.write(f"account {exact}\naccount {long}\n")
    w = JournalWriter(books, git_commit=False)
    w.append_transaction("2026-08-20", "Pay", [(exact, "$492.30"), (long, "$1.00"), (short, "$-493.30")])
    assert books.total(exact) == 492.30 and books.total(long) == 1.0


def test_undeclared_account_is_rolled_back(books):
    w = JournalWriter(books, git_commit=False)
    main_before = books.journal.read_text()
    with pytest.raises(LedgerError, match="rejected"):
        w.append_transaction(
            "2026-08-20", "Typo", [("expenses:grocerys", "$12.00"), ("assets:bank:checking", "$-12.00")]
        )
    assert books.journal.read_text() == main_before
    assert not (books.journal_dir / "manual/2026-08.journal").exists()
    assert not (books.journal_dir / "manual").exists() or not any((books.journal_dir / "manual").iterdir())


def test_failed_assertion_is_rolled_back(books):
    w = JournalWriter(books, git_commit=False)
    w.append_transaction(
        "2026-08-20", "Kroger", [("expenses:groceries", "$12.00"), ("assets:bank:checking", "$-12.00")]
    )
    imp = "imports/simplefin/2026-08.journal"
    good = format_transaction(
        "2026-08-21", "balance check", [("assets:bank:checking", "$0 = $-12.00")], tags={"sync_run": "1"}
    )
    w.commit([Append(imp, good)])
    before = (books.journal_dir / imp).read_text()
    bad = format_transaction(
        "2026-08-22", "balance check", [("assets:bank:checking", "$0 = $99.00")], tags={"sync_run": "2"}
    )
    with pytest.raises(LedgerError):
        w.commit([Append(imp, bad)])
    assert (books.journal_dir / imp).read_text() == before


def test_multi_file_commit_is_all_or_nothing(books):
    w = JournalWriter(books, git_commit=False)
    ok = format_transaction("2026-08-20", "ok", [("expenses:groceries", "$1.00"), ("assets:bank:checking", "$-1.00")])
    bad = format_transaction("2026-08-20", "bad", [("expenses:nope", "$1.00"), ("assets:bank:checking", "$-1.00")])
    with pytest.raises(LedgerError):
        w.commit([Append("imports/a/2026-08.journal", ok), Append("imports/b/2026-08.journal", bad)])
    assert not (books.journal_dir / "imports/a/2026-08.journal").exists()
    assert "imports/" not in books.journal.read_text()


def test_git_commit_when_repo(books):
    subprocess.run(["git", "init", "-q", str(books.journal_dir)], check=True)
    w = JournalWriter(books, git_commit=True)
    _, res = w.append_transaction(
        "2026-08-20", "Kroger", [("expenses:groceries", "$12.00"), ("assets:bank:checking", "$-12.00")]
    )
    assert res.commit and len(res.commit) == 40
    log = subprocess.run(
        ["git", "-C", str(books.journal_dir), "log", "--oneline"], capture_output=True, text=True
    ).stdout
    assert "Kroger" in log
    tracked = subprocess.run(
        ["git", "-C", str(books.journal_dir), "ls-files"], capture_output=True, text=True
    ).stdout.split()
    assert not [name for name in tracked if name.startswith(".tally.")]  # lock files are not journal history


def test_tags_are_sanitized():
    block = format_transaction(
        "2026-08-20", "x", [("a", "$1"), ("b", "")], tags={"ext_id": "a,b"}, comment_lines=["memo: hi"]
    )
    assert "ext_id:a;b" in block and "    ; memo: hi" in block


def test_free_text_cannot_forge_tags(tmp_path):
    """Imported payees and memos are set by others: `;` in a title or `, key:` in a comment must stay text."""
    block = format_transaction(
        "2026-10-01",
        "Order 5; transfer:po_X, ext_id:stripe:txn_B, x:",
        [("assets:a", "$1"), ("equity:u", "")],
        tags={"ext_id": "stripe:txn_A", "connector": "stripe"},
        comment_lines=[
            "memo: thanks, ext_id:stripe:txn_D,\nsecond: line",
            "desc: a, transfer:po_Y",
            "plain words ext_id:stripe:txn_E",
        ],
    )
    journal = tmp_path / "t.journal"
    journal.write_text(block)
    out = subprocess.run(["hledger", "-f", str(journal), "print", "-O", "json"], capture_output=True, text=True)
    (txn,) = json.loads(out.stdout)
    assert txn["ttags"] == [
        ["ext_id", "stripe:txn_A"],
        ["connector", "stripe"],
        ["memo", "thanks; ext_id:stripe:txn_D; second: line"],
        ["desc", "a; transfer:po_Y"],
        ["note", "plain words ext_id:stripe:txn_E"],
    ]
    assert txn["tdescription"] == "Order 5, transfer:po_X, ext_id:stripe:txn_B, x:"


def test_journal_inside_another_repo_is_not_committed(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)  # parent repo
    (tmp_path / ".gitignore").write_text("data/\n")
    nested = tmp_path / "data" / "journal"
    main = layout.init_journal_dir(nested)
    (nested / layout.ACCOUNTS).write_text(
        layout.DEFAULT_ACCOUNTS + "account assets:bank:checking\naccount expenses:groceries\n"
    )
    from tally_core import git as gitmod

    assert gitmod.is_repo(tmp_path) and not gitmod.is_repo(nested)
    w = JournalWriter(Ledger(main, today=TODAY), git_commit=True)
    _, res = w.append_transaction(
        "2026-08-20", "Kroger", [("expenses:groceries", "$12.00"), ("assets:bank:checking", "$-12.00")]
    )
    assert res.commit is None and (nested / "manual/2026-08.journal").exists()
    assert w.git_commit_now("x") is None


def test_git_failure_does_not_fail_the_write(books, monkeypatch):
    subprocess.run(["git", "init", "-q", str(books.journal_dir)], check=True)
    from tally_core import git as gitmod

    def boom(directory, message):
        raise gitmod.GitError("simulated git failure")

    monkeypatch.setattr(gitmod, "commit_all", boom)
    w = JournalWriter(books, git_commit=True)
    _, res = w.append_transaction(
        "2026-08-20", "Kroger", [("expenses:groceries", "$12.00"), ("assets:bank:checking", "$-12.00")]
    )
    assert res.commit is None and books.total("expenses") == 12.0


IMP = "imports/simplefin/2026-08.journal"
ASSERTIONS = "imports/simplefin/assertions.journal"


def _asserted_books(books):
    """$-12 in checking, asserted on 08-21 from the (last-included) assertions file, as syncs write it."""
    w = JournalWriter(books, git_commit=False)
    w.append_transaction(
        "2026-08-20", "Kroger", [("expenses:groceries", "$12.00"), ("assets:bank:checking", "$-12.00")]
    )
    check = format_transaction("2026-08-21", "balance check", [("assets:bank:checking", "$0 = $-12.00")])
    w.commit([Append(ASSERTIONS, check)])
    return w


LATE = format_transaction("2026-08-21", "late", [("expenses:groceries", "$1.00"), ("assets:bank:checking", "$-1.00")])
TYPO = format_transaction("2026-08-22", "typo", [("expenses:nope", "$1.00"), ("assets:bank:checking", "")])


def test_batch_skips_assertions_only_for_intermediate_steps(books):
    w = _asserted_books(books)
    with pytest.raises(LedgerError, match="rejected"):
        w.commit([Append(IMP, LATE)])
    # a lone step that skips assertions still gets the batch's final full check
    with pytest.raises(LedgerError, match="assertion"):
        w.commit([Append(IMP, LATE)], check_assertions=False)
    assert not (books.journal_dir / IMP).exists()
    # ... but parse / declared-account errors are caught at the step itself
    with pytest.raises(LedgerError, match="rejected"):
        w.commit([Append(IMP, TYPO)], check_assertions=False)
    # the intended shape: import first, then make the assertions agree, checked as a whole
    fixed = format_transaction("2026-08-21", "balance check", [("assets:bank:checking", "$0 = $-13.00")])
    with w.batch("sync") as b:
        b.apply([Append(IMP, LATE)], check_assertions=False)
        assert books.total("expenses") == 13.0  # reads inside the batch see the step
        b.apply([Replace(ASSERTIONS, fixed)])
    assert b.result.files == [IMP, ASSERTIONS]
    books.check()


def test_check_book_waits_for_assertion_rewrite_in_same_batch(books):
    writer = _asserted_books(books)
    tools = AccountingTools(books, writer)
    import_written = threading.Event()
    continue_write = threading.Event()
    write_errors = []
    fixed = format_transaction("2026-08-21", "balance check", [("assets:bank:checking", "$0 = $-13.00")])

    def sync():
        try:
            with writer.batch("sync") as batch:
                batch.apply([Append(IMP, LATE)], check_assertions=False)
                import_written.set()
                assert continue_write.wait(5), "writer was not released"
                batch.apply([Replace(ASSERTIONS, fixed)])
        except Exception as error:
            write_errors.append(error)

    thread = threading.Thread(target=sync)
    thread.start()
    reader = None
    try:
        assert import_written.wait(5)
        result = []
        reader = threading.Thread(target=lambda: result.append(tools.check_book()))
        reader.start()
        reader.join(0.3)
        assert reader.is_alive(), "check_book read between the import and assertion rewrite"
        assert not result
    finally:
        continue_write.set()
        thread.join(5)
        if reader is not None:
            reader.join(5)
    assert not thread.is_alive() and not write_errors
    assert reader is not None and not reader.is_alive()
    assert result == ["Book checks passed: balanced transactions and balance assertions are valid."]


def test_batch_rolls_back_every_step(books):
    w = _asserted_books(books)
    before = {p: p.read_bytes() for p in books.journal_dir.rglob("*.journal")}
    with pytest.raises(LedgerError, match="rejected"):
        with w.batch("sync") as b:
            b.apply([Append(IMP, LATE)], check_assertions=False)
            b.apply([Append("imports/other/2026-08.journal", TYPO)])
    assert {p: p.read_bytes() for p in books.journal_dir.rglob("*.journal")} == before
    with pytest.raises(RuntimeError):  # the caller's own failure between steps rolls back too
        with w.batch("sync") as b:
            b.apply([Append(IMP, LATE)], check_assertions=False)
            raise RuntimeError("boom")
    assert {p: p.read_bytes() for p in books.journal_dir.rglob("*.journal")} == before


def test_batch_holds_the_lock_across_steps(books):
    w = JournalWriter(books, git_commit=False)
    ok = format_transaction("2026-08-20", "ok", [("expenses:groceries", "$1.00"), ("assets:bank:checking", "$-1.00")])
    entered, release, done = threading.Event(), threading.Event(), []

    def holder():
        with w.batch("slow") as b:
            b.apply([Append(IMP, ok)])
            entered.set()
            release.wait(5)

    def other():
        w.commit([Append("manual/2026-08.journal", ok)])
        done.append(True)

    t1 = threading.Thread(target=holder)
    t1.start()
    assert entered.wait(5)
    t2 = threading.Thread(target=other)
    t2.start()
    t2.join(0.5)
    assert not done  # blocked behind the open batch
    release.set()
    t1.join(5)
    t2.join(5)
    assert done and books.total("expenses") == 2.0


def test_rename_preserves_comments_descriptions_and_virtual_postings(books):
    from tally_core.account_rename import rename_in_batch

    writer = JournalWriter(books, git_commit=False)
    old, new = "assets:bank:checking", "assets:cash:family"
    text = f"2026-08-20 {old} mentioned in description\n    ; {old} in a comment\n    {old}  $10\n    expenses:groceries  $-10\n    ({old})  $2\n"
    writer.commit([Append("manual/2026-08.journal", text)])
    with writer.batch() as batch:
        rename_in_batch(batch, old, new)
    actual = (books.journal_dir / "manual/2026-08.journal").read_text()
    assert f"2026-08-20 {old} mentioned" in actual
    assert f"; {old} in a comment" in actual
    assert f"({new})  $2" in actual
    assert f"    {new}  $10" in actual
    books.check()


def test_rename_hledger_failure_restores_all_files(books, monkeypatch):
    from tally_core.account_rename import rename_in_batch

    writer = JournalWriter(books, git_commit=False)
    writer.append_transaction("2026-08-20", "Pay", [("assets:bank:checking", "$10"), ("expenses:groceries", "$-10")])
    before = {p: p.read_bytes() for p in books.journal_dir.rglob("*.journal")}

    def reject(*args, **kwargs):
        raise LedgerError("synthetic hledger rejection")

    monkeypatch.setattr(books, "check", reject)
    with pytest.raises(LedgerError, match="synthetic"), writer.batch() as batch:
        rename_in_batch(batch, "assets:bank:checking", "assets:new")
    assert {p: p.read_bytes() for p in before} == before


def test_a_waiting_writer_goes_before_readers_that_arrive_after_it(tmp_path):
    """#181: flock alone lets back-to-back readers overtake a waiting writer indefinitely."""
    from tally_core.journal_lock import journal_lock

    order = []
    first_reader_in, release_first = threading.Event(), threading.Event()

    def first_reader():
        with journal_lock(tmp_path):
            first_reader_in.set()
            assert release_first.wait(5)

    def writer():
        with journal_lock(tmp_path, exclusive=True):
            order.append("writer")

    def late_reader():
        with journal_lock(tmp_path):
            order.append("reader 2")

    threads = [threading.Thread(target=first_reader)]
    threads[0].start()
    assert first_reader_in.wait(5)
    threads.append(threading.Thread(target=writer))
    threads[1].start()
    deadline = time.monotonic() + 5
    while not _turnstile_taken(tmp_path) and time.monotonic() < deadline:
        time.sleep(0.01)
    threads.append(threading.Thread(target=late_reader))
    threads[2].start()
    time.sleep(0.2)
    assert order == []  # the late reader waits behind the queued writer, not beside the first reader
    release_first.set()
    for t in threads:
        t.join(5)
    assert order == ["writer", "reader 2"]


def _turnstile_taken(directory):
    import fcntl

    from tally_core.journal_lock import TURNSTILE_NAME

    path = directory / TURNSTILE_NAME
    if not path.exists():
        return False
    fd = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    else:
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    finally:
        os.close(fd)


def test_a_book_that_tracked_the_lock_file_stops_tracking_it(books):
    """Books written between #179 and #188 committed .tally.lock; the next commit untracks it, file kept."""
    from tally_core.journal_lock import LOCK_NAME

    repo = books.journal_dir
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / LOCK_NAME).touch()
    subprocess.run(["git", "-C", str(repo), "add", "-A", "."], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "old"], check=True
    )
    assert LOCK_NAME in subprocess.run(["git", "-C", str(repo), "ls-files"], capture_output=True, text=True).stdout
    JournalWriter(books, git_commit=True).append_transaction(
        "2026-08-20", "Kroger", [("expenses:groceries", "$12.00"), ("assets:bank:checking", "$-12.00")]
    )
    tracked = subprocess.run(["git", "-C", str(repo), "ls-files"], capture_output=True, text=True).stdout.split()
    assert not [name for name in tracked if name.startswith(".tally.")] and (repo / LOCK_NAME).exists()


def test_readers_open_the_turnstile_read_write_and_fall_back_to_read_only(tmp_path, monkeypatch):
    """NFS emulates flock with POSIX locks, where an exclusive lock needs a writable descriptor."""
    from tally_core import journal_lock as jl

    with jl.journal_lock(tmp_path, exclusive=True):
        pass  # creates the lock files
    opened = []
    real_open = os.open

    def spy(path, flags, *args):
        if str(path).endswith(jl.TURNSTILE_NAME):
            opened.append(flags & (os.O_RDWR | os.O_WRONLY))
        return real_open(path, flags, *args)

    monkeypatch.setattr(jl.os, "open", spy)
    with jl.journal_lock(tmp_path):
        pass
    assert opened == [os.O_RDWR]
    opened.clear()
    (tmp_path / jl.TURNSTILE_NAME).chmod(0o400)
    try:
        with jl.journal_lock(tmp_path):
            pass
    finally:
        (tmp_path / jl.TURNSTILE_NAME).chmod(0o600)
    assert opened == [os.O_RDWR, 0]  # refused read-write, passed read-only
