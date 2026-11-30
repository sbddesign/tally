"""A deleted statement row stays deleted while the files that produced it are still in the inbox (#174)."""

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tally_core.models import LedgerError
from tally_core.writer import Append
from tally_server.account_rename import rename_account
from tally_server.accounts import add_accounts
from tally_server.app import create_app
from tally_server.deletion import delete_account, delete_transaction
from tally_server.settings import Settings
from tally_server.sync import service as service_module
from tally_server.sync.journal_delta import ledger_balance
from tally_server.sync.service import MANUAL_ID

FIXTURES = Path(__file__).resolve().parents[2] / "tally-connectors" / "tests" / "fixtures" / "filedrop"
LEDGER = "assets:retirement:401k"
EXT = "hi:401k:c-2026-04-15-er"


@pytest.fixture
def inbox(tmp_path):
    root = tmp_path / "inbox" / "hi"
    shutil.copytree(FIXTURES / "k401", root / "401k")
    return root


@pytest.fixture
def app(tmp_path, inbox):
    app = create_app(
        Settings(
            token="t",
            journal_dir=tmp_path / "journal",
            git_commit=False,
            db_path=":memory:",
            secrets_dir=tmp_path / "secrets",
            inbox_dir=tmp_path / "inbox",
            dist_dir=tmp_path / "dist",
            scheduler="off",
            today=dt.date(2026, 10, 15),
        )
    )
    TestClient(app)
    app.state.ctx.sync.register("filedrop", display_name="Acme Retirement", connector_id="hi", secret=None)
    return app


@pytest.fixture
def svc(app):
    svc = app.state.ctx.sync
    svc.run("hi")
    add_accounts(app.state.ctx, [LEDGER])
    svc.set_link("hi", "401k", ledger_account=LEDGER, assert_balance=False)
    assert svc.run("hi")["txns_new"] == 5
    return svc


def ids(app):
    return [t.tags["ext_id"] for t in app.state.ctx.ledger.transactions("tag:ext_id")]


def remove(app, svc, ext=EXT):
    found = json.loads(app.state.ctx.tools.inspect_transactions(ext_id=ext))
    return delete_transaction(svc, found["transactions"][0]["transaction_id"], found["revision"])


def groups(run, code):
    return [g for g in run["warning_groups"] if g["code"] == code]


def rewrite(inbox, name, old, new):
    path = inbox / "401k" / name
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def test_deleted_row_is_not_reimported_and_is_flagged_on_every_run(app, svc):
    remove(app, svc)
    for _ in range(2):
        run = svc.run("hi")
        assert run["status"] == "done" and run["txns_new"] == 0
        assert EXT not in ids(app)
        (group,) = groups(run, "deleted_row_still_in_source")
        assert [item["id"] for item in group["items"]] == [EXT]
        assert group["external_account_id"] == "401k"
        assert run["accounts"]["accounts"][0]["deleted_held"] == 1


def test_a_row_corrected_in_the_source_comes_back_under_the_same_id(app, svc, inbox):
    remove(app, svc)
    csv = next(p.name for p in (inbox / "401k").glob("*.csv") if "c-2026-04-15-er" in p.read_text())
    line = next(x for x in (inbox / "401k" / csv).read_text().splitlines() if "c-2026-04-15-er" in x)
    amount = line.split(",")[1]
    rewrite(inbox, csv, line, line.replace(amount, str(float(amount) + 1)))
    run = svc.run("hi")
    assert run["txns_new"] == 1 and EXT in ids(app)
    assert not groups(run, "deleted_row_still_in_source")


def test_agent_can_restore_a_held_row_and_delete_it_again(app, svc):
    c = app.state.ctx
    remove(app, svc)
    add_accounts(c, ["income:employer"])
    assert not c.tools.import_transaction(
        "2026-04-15",
        "Restored",
        [
            {"account": LEDGER, "amount": "250", "currency": "USD"},
            {"account": "income:employer", "amount": "-250", "currency": "USD"},
        ],
        EXT,
    ).startswith("ERROR")
    svc.rebuild_index()
    run = svc.run("hi")
    assert run["txns_new"] == 0 and ids(app).count(EXT) == 1
    assert not groups(run, "deleted_row_still_in_source")
    remove(app, svc)
    assert svc.run("hi")["txns_new"] == 0 and EXT not in ids(app)


def test_tombstone_survives_index_rebuild(app, svc):
    remove(app, svc)
    svc.rebuild_index()
    assert svc.run("hi")["txns_new"] == 0 and EXT not in ids(app)


def test_same_content_under_a_new_id_imports_but_is_flagged(app, svc, inbox):
    remove(app, svc)
    csv = next(p.name for p in (inbox / "401k").glob("*.csv") if "c-2026-04-15-er" in p.read_text())
    rewrite(inbox, csv, "c-2026-04-15-er", "reminted-er")
    run = svc.run("hi")
    assert run["txns_new"] == 1 and "hi:401k:reminted-er" in ids(app)
    (group,) = groups(run, "matches_deleted_row")
    assert [item["id"] for item in group["items"]] == ["hi:401k:reminted-er"]
    summary = run["accounts"]["accounts"][0]
    assert summary["possible_duplicates"] == 1


def test_one_deleted_row_flags_only_one_new_row(app, svc, inbox):
    remove(app, svc)
    csv = next(p.name for p in (inbox / "401k").glob("*.csv") if "c-2026-04-15-er" in p.read_text())
    path = inbox / "401k" / csv
    line = next(x for x in path.read_text().splitlines() if "c-2026-04-15-er" in x)
    text = path.read_text().replace(
        line, line.replace("c-2026-04-15-er", "a") + "\n" + line.replace("c-2026-04-15-er", "b")
    )
    path.write_text(text)
    run = svc.run("hi")
    assert run["txns_new"] == 2
    (group,) = groups(run, "matches_deleted_row")
    assert len(group["items"]) == 1


def test_duplicate_still_present_leaves_no_tombstone(app, svc):
    c = app.state.ctx
    block = f"2026-04-15 Twin  ; ext_id:{EXT}\n    {LEDGER}  $250\n    equity:unclassified\n\n"
    c.writer.commit([Append("manual/duplicates.journal", block)])
    c.sync.rebuild_index()
    found = json.loads(c.tools.inspect_transactions("Twin"))
    delete_transaction(svc, found["transactions"][0]["transaction_id"], found["revision"])
    assert not c.db.one("SELECT 1 FROM deleted_imports WHERE ext_txn_id=?", (EXT,))
    remove_ = json.loads(c.tools.inspect_transactions("Employer match"))
    target = next(t for t in remove_["transactions"] if t["ext_id"] == EXT)
    delete_transaction(svc, target["transaction_id"], remove_["revision"])
    assert c.db.one("SELECT 1 FROM deleted_imports WHERE ext_txn_id=?", (EXT,))


def test_other_feeds_leave_no_tombstone(app, svc):
    c = app.state.ctx
    add_accounts(c, ["assets:bank:checking", "expenses:groceries"])
    assert not c.tools.import_transaction(
        "2026-08-18",
        "From elsewhere",
        [
            {"account": "assets:bank:checking", "amount": "-12", "currency": "USD"},
            {"account": "expenses:groceries", "amount": "12", "currency": "USD"},
        ],
        "fixture:repair",
    ).startswith("ERROR")
    svc.rebuild_index()
    remove(app, svc, "fixture:repair")
    assert not c.db.one("SELECT 1 FROM deleted_imports WHERE ext_txn_id='fixture:repair'")


REGISTER = "date,amount,description,id\n2026-03-01,100,Payroll,p1\n2026-03-05,-20,Grocer,g1\n"
PLAIN_RULES = "skip 1\nfields date, amount, description, _\ndate-format %Y-%m-%d\naccount1 assets:filedrop\n"
CODE_RULES = "skip 1\nfields date, amount, description, code\ndate-format %Y-%m-%d\naccount1 assets:filedrop\n"
MANUAL = "assets:register"


def coded_source(folder):
    """The upload whose rules read the id column. Directory order varies by filesystem, so never take the first match."""
    (path,) = folder.glob("*-second.csv")
    return path


def upload(svc, slug, name, rules):
    token = svc.stage_upload(slug, name, REGISTER.encode())
    svc.preview_import(slug, token, rules)
    svc.commit_import(slug, token)
    deadline = time.monotonic() + 10
    while MANUAL_ID in svc._active and time.monotonic() < deadline:
        time.sleep(0.02)
    assert MANUAL_ID not in svc._active


@pytest.fixture
def doubled(app):
    """The incident: one register uploaded twice under different rules, so its rows carry two ID families."""
    svc = app.state.ctx.sync
    svc.add_manual_account(name="Register", ledger_account=MANUAL)
    slug = svc.manual_link(MANUAL)["external_id"]
    upload(svc, slug, "first.csv", PLAIN_RULES)
    upload(svc, slug, "second.csv", CODE_RULES)
    assert ledger_balance(app.state.ctx.ledger, MANUAL, "USD") == 160
    return slug


def disk_app(tmp_path):
    return create_app(
        Settings(
            token="t",
            journal_dir=tmp_path / "journal",
            git_commit=False,
            db_path=str(tmp_path / "db.sqlite"),
            secrets_dir=tmp_path / "secrets",
            inbox_dir=tmp_path / "inbox",
            dist_dir=tmp_path / "dist",
            scheduler="off",
            today=dt.date(2026, 10, 15),
        )
    )


@pytest.fixture
def app_on_disk(tmp_path):
    app = disk_app(tmp_path)
    svc = app.state.ctx.sync
    svc.add_manual_account(name="Register", ledger_account=MANUAL)
    slug = svc.manual_link(MANUAL)["external_id"]
    upload(svc, slug, "first.csv", PLAIN_RULES)
    upload(svc, slug, "second.csv", CODE_RULES)
    assert ledger_balance(app.state.ctx.ledger, MANUAL, "USD") == 160
    return app, slug


def test_cleaning_up_a_doubled_register_stays_clean(app, doubled):
    c = app.state.ctx
    family = [e for e in ids(app) if e.endswith((":p1", ":g1"))]
    assert len(family) == 2
    for ext in family:
        remove(app, c.sync, ext)
        # A refresh in the middle of the cleanup must not put back what was just deleted.
        assert c.sync.run(MANUAL_ID)["txns_new"] == 0
    assert ledger_balance(c.ledger, MANUAL, "USD") == 80
    run = c.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and ledger_balance(c.ledger, MANUAL, "USD") == 80
    (group,) = groups(run, "deleted_row_still_in_source")
    assert sorted(item["id"] for item in group["items"]) == sorted(family)


def test_link_preview_does_not_count_deleted_rows(app, doubled):
    c = app.state.ctx
    family = [e for e in ids(app) if e.endswith((":p1", ":g1"))]
    for ext in family:
        remove(app, c.sync, ext)
    assert c.sync.pending_upload_preview(MANUAL_ID, doubled, ledger_account=MANUAL) is None


def test_deleting_a_manual_account_clears_only_its_tombstones(app, doubled):
    c = app.state.ctx
    other = f"{MANUAL_ID}:other:x"
    c.db.execute(
        "INSERT INTO deleted_imports(book_id,connector_id,ext_txn_id,posted,deleted_at) VALUES(?,?,?,?,?)",
        (c.book_id, MANUAL_ID, other, "2026-01-01", "now"),
    )
    for ext in ids(app):
        remove(app, c.sync, ext)
    assert c.db.one("SELECT COUNT(*) AS n FROM deleted_imports")["n"] > 1
    delete_account(c.sync, MANUAL, MANUAL)
    assert [r["ext_txn_id"] for r in c.db.query("SELECT ext_txn_id FROM deleted_imports")] == [other]


def test_balance_derived_from_files_leaves_out_deleted_rows(app, doubled):
    c = app.state.ctx
    for ext in [e for e in ids(app) if e.endswith((":p1", ":g1"))]:
        remove(app, c.sync, ext)
    run = c.sync.run(MANUAL_ID)
    summary = run["accounts"]["accounts"][0]
    assert Decimal(summary["balance"]) == 80 and summary["reconciled"] is True
    assert "Feed balances need reconciliation" not in c.tools.check_book()


def test_statement_balance_stands_when_a_row_is_deleted(app):
    svc = app.state.ctx.sync
    svc.run("hi")
    add_accounts(app.state.ctx, [LEDGER, "income:unrealized-gains:401k"])
    svc.set_link("hi", "401k", ledger_account=LEDGER, valuation_account="income:unrealized-gains:401k")
    svc.run("hi")
    remove(app, svc)
    run = svc.run("hi")
    summary = run["accounts"]["accounts"][0]
    assert summary["balance"] == "13050.00" and Decimal(summary["delta"]) == 250
    assert summary["valuations"] == 0 and summary["deleted_held"] == 1
    assert "difference $250.00" in app.state.ctx.tools.check_book()


def add_row(inbox, new_id):
    path = inbox / "401k" / "contributions.csv"
    line = next(x for x in path.read_text().splitlines() if "c-2026-04-15-er" in x)
    path.write_text(path.read_text().replace(line, line + "\n" + line.replace("c-2026-04-15-er", new_id)))


def test_a_new_id_is_flagged_even_while_the_deleted_row_is_still_in_the_file(app, svc, inbox):
    remove(app, svc)
    add_row(inbox, "extra")
    run = svc.run("hi")
    assert run["txns_new"] == 1 and "hi:401k:extra" in ids(app) and EXT not in ids(app)
    assert groups(run, "deleted_row_still_in_source")
    (group,) = groups(run, "matches_deleted_row")
    assert [item["id"] for item in group["items"]] == ["hi:401k:extra"]
    assert run["accounts"]["accounts"][0]["possible_duplicates"] == 1


def restore(app, ext, account, amount, date):
    assert not app.state.ctx.tools.import_transaction(
        date,
        "Restored",
        [
            {"account": account, "amount": str(amount), "currency": "USD"},
            {"account": "equity:unclassified", "amount": str(-amount), "currency": "USD"},
        ],
        ext,
    ).startswith("ERROR")


def test_a_restored_row_is_no_longer_a_deleted_row(app, svc, inbox):
    remove(app, svc)
    restore(app, EXT, LEDGER, 250, "2026-04-15")
    add_row(inbox, "extra")
    run = svc.run("hi")
    assert run["txns_new"] == 1 and not groups(run, "matches_deleted_row")


def test_a_restored_row_counts_in_a_derived_balance(app, doubled):
    c = app.state.ctx
    family = [e for e in ids(app) if e.endswith((":p1", ":g1"))]
    for ext in family:
        remove(app, c.sync, ext)
    p1 = next(e for e in family if e.endswith(":p1"))
    restore(app, p1, MANUAL, 100, "2026-03-01")
    assert Decimal(c.sync.run(MANUAL_ID)["accounts"]["accounts"][0]["balance"]) == 180


def test_a_match_stays_flagged_until_it_is_reviewed(app, svc, inbox):
    remove(app, svc)
    rewrite(inbox, "contributions.csv", "c-2026-04-15-er", "reminted-er")
    svc.run("hi")
    for _ in range(2):
        run = svc.run("hi")
        (group,) = groups(run, "matches_deleted_row")
        assert [item["id"] for item in group["items"]] == ["hi:401k:reminted-er"]
        assert run["accounts"]["accounts"][0]["possible_duplicates"] == 1
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    run = svc.run("hi")
    assert "possible_duplicates" not in run["accounts"]["accounts"][0]


def test_a_match_clears_when_it_is_removed_and_stays_deleted(app, svc, inbox):
    remove(app, svc)
    rewrite(inbox, "contributions.csv", "c-2026-04-15-er", "reminted-er")
    svc.run("hi")
    remove(app, svc, "hi:401k:reminted-er")
    run = svc.run("hi")
    assert run["txns_new"] == 0 and "hi:401k:reminted-er" not in ids(app)
    assert all(not group["items"] for group in groups(run, "matches_deleted_row"))


def test_cleaned_register_is_not_called_reconciled_after_a_remint(app, doubled):
    c = app.state.ctx
    family = [e for e in ids(app) if e.endswith((":p1", ":g1"))]
    for ext in family:
        remove(app, c.sync, ext)
    folder = c.sync.inbox_dir(MANUAL_ID) / doubled
    source = coded_source(folder)
    source.write_text(source.read_text().replace(",p1", ",p2").replace(",g1", ",g2"))
    c.sync.run(MANUAL_ID)
    run = c.sync.run(MANUAL_ID)
    assert ledger_balance(c.ledger, MANUAL, "USD") == 160
    summary = run["accounts"]["accounts"][0]
    assert summary["possible_duplicates"] == 2 and summary["reconciled"] is False
    # The family that was kept has the same dates and amounts and is not flagged.
    (group,) = groups(run, "matches_deleted_row")
    assert all(item["id"].endswith((":p2", ":g2")) for item in group["items"]) and len(group["items"]) == 2


def test_rename_then_remint_is_flagged(app, doubled):
    c = app.state.ctx
    for ext in [e for e in ids(app) if e.endswith((":p1", ":g1"))]:
        remove(app, c.sync, ext)
    rename_account(c.sync, MANUAL, "assets:renamed")
    folder = c.sync.inbox_dir(MANUAL_ID) / doubled
    source = coded_source(folder)
    source.write_text(source.read_text().replace(",p1", ",p2").replace(",g1", ",g2"))
    run = c.sync.run(MANUAL_ID)
    (group,) = groups(run, "matches_deleted_row")
    assert len(group["items"]) == 2


def edit_journal_date(c, ext, old, new):
    found = json.loads(c.tools.inspect_transactions(ext_id=ext))
    entry = found["transactions"][0]["journal_entry"]
    assert old in entry
    result = c.tools.update_transaction(
        ext_id=ext, expected_revision=found["revision"], journal_entry=entry.replace(old, new, 1)
    )
    assert not result.startswith("ERROR"), result


def test_editing_the_journal_entry_is_not_a_source_correction(app, svc):
    c = app.state.ctx
    edit_journal_date(c, EXT, "2026-04-15", "2026-04-16")
    remove(app, svc)
    run = svc.run("hi")
    assert run["txns_new"] == 0 and EXT not in ids(app)
    assert groups(run, "deleted_row_still_in_source")


def test_source_record_survives_index_rebuild(app, svc):
    c = app.state.ctx
    edit_journal_date(c, EXT, "2026-04-15", "2026-04-16")
    svc.rebuild_index()
    remove(app, svc)
    assert svc.run("hi")["txns_new"] == 0 and EXT not in ids(app)


def test_legacy_row_is_held_even_after_a_journal_edit(app, svc):
    c = app.state.ctx
    c.db.execute("DELETE FROM import_sources")
    edit_journal_date(c, EXT, "2026-04-15", "2026-04-16")
    remove(app, svc)
    run = svc.run("hi")
    assert run["txns_new"] == 0 and EXT not in ids(app)
    assert groups(run, "deleted_row_still_in_source")


def test_legacy_row_is_held_when_its_file_changes_and_can_be_restored(app, svc, inbox):
    c = app.state.ctx
    c.db.execute("DELETE FROM import_sources")
    remove(app, svc)
    rewrite(inbox, "contributions.csv", "250.00,Employer match", "251.00,Employer match")
    run = svc.run("hi")
    assert run["txns_new"] == 0 and EXT not in ids(app)
    (group,) = groups(run, "deleted_row_still_in_source")
    assert "import_transaction" in group["message"]
    restore(app, EXT, LEDGER, 251, "2026-04-15")
    assert svc.run("hi")["txns_new"] == 0 and ids(app).count(EXT) == 1


def test_legacy_row_still_finds_a_reminted_copy(app, svc, inbox):
    c = app.state.ctx
    c.db.execute("DELETE FROM import_sources")
    remove(app, svc)
    rewrite(inbox, "contributions.csv", "c-2026-04-15-er", "reminted-er")
    run = svc.run("hi")
    (group,) = groups(run, "matches_deleted_row")
    assert [item["id"] for item in group["items"]] == ["hi:401k:reminted-er"]


def fail_after_journal_write(c, monkeypatch):
    original = c.db.execute

    def fail(sql, params=()):
        # Recovery inserts with no run ID, and it runs before the write.
        if sql.startswith("INSERT OR IGNORE INTO imported_txns") and params[3] is not None:
            raise RuntimeError("synthetic failure after the journal write")
        return original(sql, params)

    monkeypatch.setattr(c.db, "execute", fail)


def remint_after_cleanup(app, doubled):
    c = app.state.ctx
    for ext in [e for e in ids(app) if e.endswith((":p1", ":g1"))]:
        remove(app, c.sync, ext)
    folder = c.sync.inbox_dir(MANUAL_ID) / doubled
    source = coded_source(folder)
    source.write_text(source.read_text().replace(",p1", ",p2").replace(",g1", ",g2"))


def test_a_same_size_edit_with_an_unchanged_mtime_still_imports(app, doubled):
    c = app.state.ctx
    source = coded_source(c.sync.inbox_dir(MANUAL_ID) / doubled)
    before = source.stat()
    text = source.read_text()
    source.write_text(text.replace(",p1", ",p2"))
    os.utime(source, ns=(before.st_atime_ns, before.st_mtime_ns))
    after = source.stat()
    assert (after.st_size, after.st_mtime_ns) == (before.st_size, before.st_mtime_ns) and source.read_text() != text
    assert c.sync.run(MANUAL_ID)["txns_new"] == 1
    assert any(e.endswith(":p2") for e in ids(app))


def test_failure_after_the_journal_write_keeps_the_flag_and_source(app, doubled, monkeypatch):
    c = app.state.ctx
    remint_after_cleanup(app, doubled)
    with monkeypatch.context() as patch:
        fail_after_journal_write(c, patch)
        assert c.sync.run(MANUAL_ID)["status"] != "done"
    assert ledger_balance(c.ledger, MANUAL, "USD") == 160  # the journal write landed
    run = c.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0
    summary = run["accounts"]["accounts"][0]
    assert summary["possible_duplicates"] == 2 and summary["reconciled"] is False
    (group,) = groups(run, "matches_deleted_row")
    assert all(item["id"].endswith((":p2", ":g2")) for item in group["items"])
    # A later edit and delete still judges the file row by what the file said.
    p2 = next(e for e in ids(app) if e.endswith(":p2"))
    edit_journal_date(c, p2, "2026-03-01", "2026-03-02")
    remove(app, c.sync, p2)
    assert c.sync.run(MANUAL_ID)["txns_new"] == 0 and p2 not in ids(app)


def test_a_failed_journal_write_leaves_nothing_flagged(app, doubled, monkeypatch):
    c = app.state.ctx
    remint_after_cleanup(app, doubled)
    with monkeypatch.context() as patch:

        def refuse(*_args, **_kwargs):
            raise LedgerError("synthetic journal rejection")

        patch.setattr(c.writer, "batch", refuse)
        assert c.sync.run(MANUAL_ID)["status"] != "done"
    assert ledger_balance(c.ledger, MANUAL, "USD") == 80
    run = c.sync.run(MANUAL_ID)  # the retry plans again and writes the rows, flagged
    assert run["txns_new"] == 2 and run["accounts"]["accounts"][0]["possible_duplicates"] == 2


KILLED_SYNC = """
import datetime as dt, os, sys
from pathlib import Path
from tally_server.app import create_app
from tally_server.settings import Settings
from tally_server.sync.service import MANUAL_ID
root = Path(sys.argv[1])
app = create_app(Settings(token="t", journal_dir=root / "journal", git_commit=False, db_path=str(root / "db.sqlite"),
    secrets_dir=root / "secrets", inbox_dir=root / "inbox", dist_dir=root / "dist", scheduler="off",
    today=dt.date(2026, 10, 15)))
c = app.state.ctx
original = c.db.execute
def die(sql, params=()):
    if sql.startswith("INSERT OR IGNORE INTO imported_txns") and params[3] is not None:
        os._exit(9)
    return original(sql, params)
c.db.execute = die
c.sync.run(MANUAL_ID, wait=True)
os._exit(0)
"""


def test_process_killed_after_the_journal_write_keeps_the_flag(tmp_path, app_on_disk):
    app, doubled = app_on_disk
    remint_after_cleanup(app, doubled)
    app.state.ctx.db.close()
    done = subprocess.run([sys.executable, "-c", KILLED_SYNC, str(tmp_path)], capture_output=True, text=True)
    assert done.returncode == 9, done.stderr
    app = disk_app(tmp_path)
    c = app.state.ctx
    assert ledger_balance(c.ledger, MANUAL, "USD") == 160
    run = c.sync.run(MANUAL_ID, wait=True)
    assert run["txns_new"] == 0
    summary = run["accounts"]["accounts"][0]
    assert summary["possible_duplicates"] == 2 and summary["reconciled"] is False
    assert source_of(c, next(e for e in ids(app) if e.endswith(":p2")))["posted"] == "2026-03-01"


def source_of(c, ext=EXT):
    return c.db.one("SELECT posted,amount,currency FROM import_sources WHERE ext_txn_id=?", (ext,))


def restore_employer_match(c, amount="250"):
    add_accounts(c, ["income:employer"])
    assert not c.tools.import_transaction(
        "2026-04-15",
        "Restored",
        [
            {"account": LEDGER, "amount": amount, "currency": "USD"},
            {"account": "income:employer", "amount": f"-{amount}", "currency": "USD"},
        ],
        EXT,
    ).startswith("ERROR")


def correct_employer_match(inbox):
    """Moves the source row from $250 to $251; returns how to undo that."""
    path = next(p for p in (inbox / "401k").glob("*.csv") if "c-2026-04-15-er" in p.read_text())
    before = path.read_text()
    line = next(x for x in before.splitlines() if "c-2026-04-15-er" in x)
    amount = line.split(",")[1]
    assert Decimal(amount) == 250
    path.write_text(before.replace(line, line.replace(amount, "251")))
    return lambda: path.write_text(before)


def refuse_at_entry(c, patch):
    def refuse(*_args, **_kwargs):
        raise LedgerError("synthetic journal rejection")

    patch.setattr(c.writer, "batch", refuse)


def roll_back_inside_batch(_c, patch):
    def refuse(*_args, **_kwargs):
        raise LedgerError("synthetic rejection after the rows were applied")

    patch.setattr(service_module.jd, "render_assertions", refuse)


@pytest.mark.parametrize("reject", [refuse_at_entry, roll_back_inside_batch])
def test_a_rejected_correction_never_becomes_what_the_file_said(app, svc, inbox, monkeypatch, reject):
    c = app.state.ctx
    known = source_of(c)
    remove(app, svc)
    undo = correct_employer_match(inbox)
    before = {p: p.read_bytes() for p in c.ledger.journal_dir.rglob("*.journal")}
    with monkeypatch.context() as patch:
        reject(c, patch)
        assert svc.run("hi")["status"] != "done"
    assert {p: p.read_bytes() for p in c.ledger.journal_dir.rglob("*.journal")} == before
    assert source_of(c) == known
    assert not c.db.query("SELECT 1 FROM pending_import_sources")
    undo()
    restore_employer_match(c)
    remove(app, svc)
    assert c.db.one("SELECT amount,source_known FROM deleted_imports WHERE ext_txn_id=?", (EXT,)) == {
        "amount": known["amount"],
        "source_known": 1,
    }
    run = svc.run("hi")
    assert run["txns_new"] == 0 and EXT not in ids(app)
    assert groups(run, "deleted_row_still_in_source")


KILLED_BEFORE_WRITE = """
import datetime as dt, os, sys
from pathlib import Path
from tally_server.app import create_app
from tally_server.settings import Settings
from tally_server.sync.service import MANUAL_ID
root = Path(sys.argv[1])
app = create_app(Settings(token="t", journal_dir=root / "journal", git_commit=False, db_path=str(root / "db.sqlite"),
    secrets_dir=root / "secrets", inbox_dir=root / "inbox", dist_dir=root / "dist", scheduler="off",
    today=dt.date(2026, 10, 15)))
c = app.state.ctx
c.writer.batch = lambda *_args, **_kwargs: os._exit(9)
c.sync.run(MANUAL_ID, wait=True)
os._exit(0)
"""


def test_process_killed_before_the_journal_write_leaves_no_source_evidence(tmp_path, app_on_disk):
    app, slug = app_on_disk
    c = app.state.ctx
    p1 = next(e for e in ids(app) if e.endswith(":p1"))
    known = source_of(c, p1)
    remove(app, c.sync, p1)
    path = coded_source(c.sync.inbox_dir(MANUAL_ID) / slug)
    original = path.read_text()
    path.write_text(original.replace("100,Payroll", "101,Payroll"))
    journal = {p: p.read_bytes() for p in c.ledger.journal_dir.rglob("*.journal")}
    c.db.close()
    done = subprocess.run([sys.executable, "-c", KILLED_BEFORE_WRITE, str(tmp_path)], capture_output=True, text=True)
    assert done.returncode == 9, done.stderr
    app = disk_app(tmp_path)
    c = app.state.ctx
    assert {p: p.read_bytes() for p in c.ledger.journal_dir.rglob("*.journal")} == journal
    assert source_of(c, p1) == known
    assert not c.db.query("SELECT 1 FROM pending_import_sources")  # settled at startup
    path.write_text(original)
    add_accounts(c, ["income:employer"])
    assert not c.tools.import_transaction(
        "2026-03-01",
        "Restored",
        [
            {"account": MANUAL, "amount": "100", "currency": "USD"},
            {"account": "income:employer", "amount": "-100", "currency": "USD"},
        ],
        p1,
    ).startswith("ERROR")
    remove(app, c.sync, p1)
    run = c.sync.run(MANUAL_ID, wait=True)
    assert run["txns_new"] == 0 and p1 not in ids(app)
    assert groups(run, "deleted_row_still_in_source")


def leave_pending(c, amount):
    """What a sync that died at the journal write leaves behind, as far as this row goes."""
    c.db.execute(
        "INSERT INTO pending_import_sources(book_id,connector_id,ext_txn_id,posted,amount,currency,journal_file,entry) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (c.book_id, "hi", EXT, "2026-04-15", amount, "USD", "hi/2026.journal", f"2026-04-15 * sync row {amount}"),
    )


def test_a_row_restored_by_hand_is_not_the_one_a_dead_sync_meant(app, svc):
    c = app.state.ctx
    assert source_of(c)
    remove(app, svc)
    leave_pending(c, "251.00")
    restore_employer_match(c, "251")  # same ID, date and amount as the attempt, but not its entry
    svc.rebuild_index()
    assert source_of(c) is None  # neither the attempt nor the row deleted earlier describes this one
    assert not c.db.query("SELECT 1 FROM pending_import_sources")
    remove(app, svc)
    run = svc.run("hi")
    assert run["txns_new"] == 0 and EXT not in ids(app)
    assert groups(run, "deleted_row_still_in_source")


def test_deleting_before_recovery_settles_a_row_treats_its_source_as_unknown(app, svc):
    c = app.state.ctx
    remove(app, svc)
    restore_employer_match(c)
    leave_pending(c, "251.00")
    remove(app, svc)
    row = c.db.one("SELECT source_known FROM deleted_imports WHERE ext_txn_id=?", (EXT,))
    assert row["source_known"] == 0
    assert not c.db.query("SELECT 1 FROM pending_import_sources")
    run = svc.run("hi")
    assert run["txns_new"] == 0 and EXT not in ids(app)


def test_a_landed_correction_edited_before_a_retry_does_not_inherit_the_earlier_source(app, svc, inbox, monkeypatch):
    c = app.state.ctx
    assert source_of(c)["amount"] == "250.00"
    remove(app, svc)
    correct_employer_match(inbox)
    with monkeypatch.context() as patch:
        fail_after_journal_write(c, patch)
        assert svc.run("hi")["status"] != "done"
    assert EXT in ids(app)  # the journal write landed
    edit_journal_date(c, EXT, "2026-04-15", "2026-04-16")
    assert svc.run("hi")["txns_new"] == 0
    assert source_of(c) is None
    remove(app, svc)
    assert c.db.one("SELECT source_known FROM deleted_imports WHERE ext_txn_id=?", (EXT,))["source_known"] == 0
    run = svc.run("hi")
    assert run["txns_new"] == 0 and EXT not in ids(app)
    assert groups(run, "deleted_row_still_in_source")


def test_a_correction_edited_after_a_kill_does_not_inherit_the_earlier_source(tmp_path, app_on_disk):
    app, slug = app_on_disk
    c = app.state.ctx
    p1 = next(e for e in ids(app) if e.endswith(":p1"))
    assert source_of(c, p1)
    remove(app, c.sync, p1)
    path = coded_source(c.sync.inbox_dir(MANUAL_ID) / slug)
    path.write_text(path.read_text().replace("100,Payroll", "101,Payroll"))
    c.db.close()
    done = subprocess.run([sys.executable, "-c", KILLED_SYNC, str(tmp_path)], capture_output=True, text=True)
    assert done.returncode == 9, done.stderr
    journal = next(p for p in (tmp_path / "journal").rglob("*.journal") if p1 in p.read_text())
    lines = journal.read_text().splitlines(keepends=True)
    at = next(i for i, line in enumerate(lines) if p1 in line)
    start = next(i for i in range(at, -1, -1) if lines[i].startswith("2026-03-01"))
    lines[start] = lines[start].replace("2026-03-01", "2026-03-02", 1)
    journal.write_text("".join(lines))  # while the server is stopped
    app = disk_app(tmp_path)
    c = app.state.ctx
    assert source_of(c, p1) is None
    remove(app, c.sync, p1)
    run = c.sync.run(MANUAL_ID, wait=True)
    assert run["txns_new"] == 0 and p1 not in ids(app)
    assert groups(run, "deleted_row_still_in_source")


def test_generated_rows_leave_no_tombstone(app):
    c = app.state.ctx
    svc = c.sync
    svc.run("hi")
    add_accounts(c, [LEDGER, "income:unrealized-gains:401k"])
    svc.set_link("hi", "401k", ledger_account=LEDGER, valuation_account="income:unrealized-gains:401k")
    svc.run("hi")
    for ext in ("hi:valuation:401k:2026-06-30", "hi:opening:401k"):
        remove(app, svc, ext)
        assert not c.db.one("SELECT 1 FROM deleted_imports WHERE ext_txn_id=?", (ext,))


def test_a_kept_match_flags_only_its_own_account(app, svc, inbox):
    shutil.copytree(inbox / "401k", inbox / "second")
    svc.run("hi")
    add_accounts(app.state.ctx, ["assets:retirement:second"])
    svc.set_link("hi", "second", ledger_account="assets:retirement:second", assert_balance=False)
    svc.run("hi")
    remove(app, svc)
    rewrite(inbox, "contributions.csv", "c-2026-04-15-er", "reminted-er")
    svc.run("hi")
    run = svc.run("hi")
    (group,) = groups(run, "matches_deleted_row")
    assert group["external_account_id"] == "401k"


def test_a_deleted_row_flags_one_new_row_across_runs(app, svc, inbox):
    remove(app, svc)
    rewrite(inbox, "contributions.csv", "c-2026-04-15-er", "reminted-er")
    svc.run("hi")
    path = inbox / "401k" / "contributions.csv"
    line = next(x for x in path.read_text().splitlines() if "reminted-er" in x)
    path.write_text(path.read_text().replace(line, line + "\n" + line.replace("reminted-er", "extra")))
    run = svc.run("hi")
    assert run["txns_new"] == 1
    (group,) = groups(run, "matches_deleted_row")
    assert [item["id"] for item in group["items"]] == ["hi:401k:reminted-er"]


def test_deleting_a_manual_account_clears_its_source_records(app, doubled):
    c = app.state.ctx
    assert c.db.one("SELECT 1 FROM import_sources WHERE connector_id=?", (MANUAL_ID,))
    for ext in ids(app):
        remove(app, c.sync, ext)
    delete_account(c.sync, MANUAL, MANUAL)
    assert not c.db.one("SELECT 1 FROM import_sources WHERE connector_id=?", (MANUAL_ID,))


def test_a_corrected_row_counts_in_a_derived_balance(app, doubled):
    c = app.state.ctx
    p1 = next(e for e in ids(app) if e.endswith(":p1"))
    remove(app, c.sync, p1)
    folder = c.sync.inbox_dir(MANUAL_ID) / doubled
    source = coded_source(folder)
    source.write_text(source.read_text().replace("100,Payroll,p1", "101,Payroll,p1"))
    run = c.sync.run(MANUAL_ID)
    assert run["txns_new"] == 1
    summary = run["accounts"]["accounts"][0]
    # The -20 row is still in the book under both sets of IDs, so the account stays flagged for that one (#240).
    assert Decimal(summary["balance"]) == 161 and summary["reconciled"] is False
    (group,) = groups(run, "possible_duplicate")
    assert [item["id"].rsplit(":", 1)[1] for item in group["items"]] == ["g1"]
