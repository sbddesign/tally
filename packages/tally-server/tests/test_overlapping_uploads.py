"""The same statement rows reaching one account under a second set of IDs are flagged, not reconciled (#240)."""

import datetime as dt
import json
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from tally_core.models import LedgerError
from tally_server.accounts import add_accounts
from tally_server.app import create_app
from tally_server.settings import Settings
from tally_server.sync.journal_delta import DUPLICATE_CODE, MATCHES_DELETED_CODE, ledger_balance
from tally_server.sync.service import MANUAL_ID
from test_deleted_import_tombstones import CODE_RULES, MANUAL, PLAIN_RULES, REGISTER, groups, ids, remove, upload

LEDGER = "assets:register"
VALUATION = "income:valuation"
HEADER = "date,amount,description,id\n"
RULES = "skip 1\nfields date, amount, description, code\ndate-format %Y-%m-%d\naccount1 assets:filedrop\n"


@pytest.fixture
def app(tmp_path):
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
    return app


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "inbox" / "hi" / "reg"
    path.mkdir(parents=True)
    (path / "csv.rules").write_text(RULES)
    return path


def link(app, *, valuation=False):
    svc = app.state.ctx.sync
    svc.register("filedrop", display_name="Acme", connector_id="hi", secret=None)
    svc.run("hi")
    add_accounts(app.state.ctx, [LEDGER, VALUATION])
    svc.set_link(
        "hi", "reg", ledger_account=LEDGER, assert_balance=True, valuation_account=VALUATION if valuation else None
    )
    return svc


def write(folder: Path, name: str, *rows: str) -> None:
    (folder / name).write_text(HEADER + "".join(f"{r}\n" for r in rows))


def account(run):
    return run["accounts"]["accounts"][0]


def flagged(run):
    return [item["id"] for g in groups(run, DUPLICATE_CODE) for item in g["items"]]


def book(app):
    return ledger_balance(app.state.ctx.ledger, LEDGER, "USD")


def doubled_manual(app):
    svc = app.state.ctx.sync
    svc.add_manual_account(name="Register", ledger_account=MANUAL)
    slug = svc.manual_link(MANUAL)["external_id"]
    upload(svc, slug, "first.csv", PLAIN_RULES)
    upload(svc, slug, "second.csv", CODE_RULES)
    return svc


def test_rows_uploaded_again_under_new_ids_are_flagged_and_not_reconciled(app):
    svc = doubled_manual(app)
    run = svc.run(MANUAL_ID)
    a = account(run)
    assert ledger_balance(app.state.ctx.ledger, MANUAL, "USD") == 160
    assert a["reconciled"] is False
    assert a["possible_duplicates"] == 2
    assert len(flagged(run)) == 2
    assert all(item.endswith((":p1", ":g1")) for item in flagged(run))
    assert "more rows with this date and amount than any one file" in groups(run, DUPLICATE_CODE)[0]["message"]


def test_the_same_upload_with_the_same_mapping_is_not_flagged(app):
    svc = app.state.ctx.sync
    svc.add_manual_account(name="Register", ledger_account=MANUAL)
    slug = svc.manual_link(MANUAL)["external_id"]
    upload(svc, slug, "first.csv", CODE_RULES)
    upload(svc, slug, "second.csv", CODE_RULES)
    run = svc.run(MANUAL_ID)
    assert ledger_balance(app.state.ctx.ledger, MANUAL, "USD") == 80
    assert flagged(run) == []
    assert account(run)["reconciled"] is True


def test_deleting_either_set_clears_the_flag(app):
    svc = doubled_manual(app)
    for ext in [e for e in ids(app) if e.endswith((":p1", ":g1"))]:
        remove(app, svc, ext)
    run = svc.run(MANUAL_ID)
    assert ledger_balance(app.state.ctx.ledger, MANUAL, "USD") == 80
    assert flagged(run) == []
    assert account(run)["reconciled"] is True


def test_deleting_the_first_set_clears_the_flag_too(app):
    svc = doubled_manual(app)
    for ext in [e for e in ids(app) if not e.endswith((":p1", ":g1"))]:
        remove(app, svc, ext)
    run = svc.run(MANUAL_ID)
    assert ledger_balance(app.state.ctx.ledger, MANUAL, "USD") == 80
    assert flagged(run) == []
    assert account(run)["reconciled"] is True


def test_a_row_deleted_and_uploaded_again_keeps_the_more_exact_flag(app):
    svc = doubled_manual(app)
    slug = svc.manual_link(MANUAL)["external_id"]
    for ext in [e for e in ids(app) if e.endswith((":p1", ":g1"))]:
        remove(app, svc, ext)
    token = svc.stage_upload(slug, "third.csv", REGISTER.replace(",p1", ",p3").replace(",g1", ",g3").encode())
    svc.preview_import(slug, token, CODE_RULES)
    svc.commit_import(slug, token)
    while MANUAL_ID in svc._active:
        pass
    run = svc.run(MANUAL_ID)
    assert flagged(run) == []
    assert len(groups(run, MATCHES_DELETED_CODE)[0]["items"]) == 2


def test_identical_and_same_value_rows_in_one_file_are_not_flagged(app, folder):
    write(folder, "a.csv", "2026-03-01,5,Coffee,", "2026-03-01,5,Coffee,", "2026-03-01,5,Lunch,", "2026-03-02,7,Bus,x")
    svc = link(app)
    run = svc.run("hi")
    assert book(app) == 22
    assert flagged(run) == []
    assert account(run)["reconciled"] is True


def test_exports_that_share_rows_under_the_same_ids_are_not_flagged(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Pay,p1", "2026-03-05,-20,Food,g1")
    write(folder, "b.csv", "2026-03-05,-20,Food,g1", "2026-03-09,-5,Bus,b1")
    run = link(app).run("hi")
    assert book(app) == 75
    assert flagged(run) == []


def test_only_the_rows_beyond_the_widest_file_are_flagged(app, folder):
    write(folder, "a.csv", "2026-03-01,5,Coffee,a1", "2026-03-01,5,Coffee,a2")
    write(folder, "b.csv", "2026-03-01,5,Coffee,b1")
    run = link(app).run("hi")
    assert book(app) == 15
    assert [item.rsplit(":", 1)[1] for item in flagged(run)] == ["b1"]


def test_only_as_many_rows_as_the_surplus_are_flagged(app, folder):
    write(folder, "a.csv", "2026-03-01,5,Coffee,a1")
    write(folder, "b.csv", "2026-03-01,5,Coffee,b1")
    write(folder, "c.csv", "2026-03-01,5,Coffee,c1")
    svc = link(app)
    run = svc.run("hi")
    assert [item.rsplit(":", 1)[1] for item in flagged(run)] == ["b1", "c1"]
    remove(app, svc, "hi:reg:a1")
    run = svc.run("hi")
    assert book(app) == 10
    assert [item.rsplit(":", 1)[1] for item in flagged(run)] == ["b1"]


def test_another_folder_is_not_counted_against_this_one(app, folder):
    # Two sources are the existing check's job, by source row. Different IDs across folders stay unflagged.
    other = folder.parent / "reg2"
    other.mkdir()
    (other / "csv.rules").write_text(RULES)
    write(other, "a.csv", "2026-03-01,5,Coffee,z1")
    write(folder, "a.csv", "2026-03-01,5,Coffee,a1")
    svc = link(app)
    svc.set_link("hi", "reg2", ledger_account=LEDGER, assert_balance=False)
    run = svc.run("hi")
    assert book(app) == 10
    assert flagged(run) == []


def test_a_description_change_that_mints_a_new_id_is_flagged(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Payroll,")
    svc = link(app)
    assert flagged(svc.run("hi")) == []
    write(folder, "a.csv", "2026-03-01,100,PAYROLL ACME,")
    run = svc.run("hi")
    assert book(app) == 200
    assert len(flagged(run)) == 1
    assert account(run)["reconciled"] is False


def test_a_replaced_file_still_counts_against_the_book(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Pay,p1")
    svc = link(app)
    svc.run("hi")
    (folder / "a.csv").unlink()
    write(folder, "b.csv", "2026-03-01,100,Pay,q1")
    run = svc.run("hi")
    assert book(app) == 200
    assert len(flagged(run)) == 1


def test_a_row_that_left_every_file_is_not_flagged(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Pay,p1", "2026-03-05,-20,Food,g1")
    svc = link(app)
    svc.run("hi")
    write(folder, "a.csv", "2026-03-05,-20,Food,g1")
    assert flagged(svc.run("hi")) == []


def test_review_clears_the_flag_for_separate_purchases(app, folder):
    write(folder, "a.csv", "2026-03-01,5,Coffee,a1")
    write(folder, "b.csv", "2026-03-01,5,Tea,b1")
    svc = link(app)
    run = svc.run("hi")
    assert account(run)["reconciled"] is False
    (group,) = groups(run, DUPLICATE_CODE)
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    run = svc.run("hi")
    assert "possible_duplicates" not in account(run)
    assert account(run)["reconciled"] is True
    # Cleared stays cleared on later syncs, and a new overlap is still flagged.
    run = svc.run("hi")
    assert "possible_duplicates" not in account(run)
    write(folder, "c.csv", "2026-03-01,5,Coffee,c1")
    run = svc.run("hi")
    assert account(run)["possible_duplicates"] == 1
    assert account(run)["reconciled"] is False


def test_a_reviewed_overlap_lets_a_valuation_through(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Pay,p1")
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,100\n")
    svc = link(app, valuation=True)
    svc.run("hi")
    write(folder, "b.csv", "2026-03-01,100,Tip,q1")
    run = svc.run("hi")
    (group,) = groups(run, DUPLICATE_CODE)
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,200\n2026-03-02,250\n")
    run = svc.run("hi")
    assert account(run)["valuations"] == 1
    assert book(app) == 250
    assert account(run)["reconciled"] is True


def test_a_valuation_does_not_absorb_the_overlap(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Pay,p1")
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,100\n")
    svc = link(app, valuation=True)
    assert account(svc.run("hi"))["reconciled"] is True
    write(folder, "b.csv", "2026-03-01,100,Pay,q1")
    run = svc.run("hi")
    assert book(app) == 200
    assert account(run)["valuations"] == 0
    assert account(run)["reconciled"] is False
    assert len(flagged(run)) == 1
    remove(app, svc, flagged(run)[0])
    run = svc.run("hi")
    assert book(app) == 100
    assert account(run)["reconciled"] is True
    assert flagged(run) == []


def test_a_first_sync_with_overlapping_files_seeds_no_opening(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Pay,p1")
    write(folder, "b.csv", "2026-03-01,100,Pay,q1")
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,100\n")
    run = link(app).run("hi")
    assert book(app) == 200
    assert account(run)["opening"] is None
    assert account(run)["reconciled"] is False
    assert len(flagged(run)) == 1


def clear(app, svc, run, how):
    if how == "review":
        (group,) = groups(run, DUPLICATE_CODE)
        svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    else:
        remove(app, svc, flagged(run)[0])


@pytest.mark.parametrize("valuation", [False, True])
@pytest.mark.parametrize(("how", "seeded", "after"), [("review", 1000, 1200), ("delete", 1100, 1200)])
def test_a_held_opening_is_seeded_once_the_overlap_clears(app, folder, valuation, how, seeded, after):
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    write(folder, "b.csv", "2026-03-01,100,Tip,b1")
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,1200\n")
    svc = link(app, valuation=valuation)
    run = svc.run("hi")
    assert account(run)["opening"] is None and account(run)["valuations"] == 0
    assert book(app) == 200
    clear(app, svc, run, how)
    run = svc.run("hi")
    assert account(run)["opening"] == f"{seeded}.00"
    assert account(run)["valuations"] == 0
    assert account(run)["reconciled"] is True
    assert book(app) == after
    run = svc.run("hi")
    assert account(run)["opening"] is None
    assert account(run)["valuations"] == 0
    assert book(app) == after


def settings_on_disk(tmp_path):
    return Settings(
        token="t",
        journal_dir=tmp_path / "journal",
        git_commit=False,
        db_path=str(tmp_path / "state.sqlite"),
        secrets_dir=tmp_path / "secrets",
        inbox_dir=tmp_path / "inbox",
        dist_dir=tmp_path / "dist",
        scheduler="off",
        today=dt.date(2026, 10, 15),
    )


def tool(app, name, **args):
    response = TestClient(app, headers={"Authorization": "Bearer t"}).post(f"/v1/books/default/tools/{name}", json=args)
    return response.json()["result"]


def edit_row(app, ext_id, edit):
    """Change a row the way a person's agent does: `edit` takes the entry's lines and returns the new ones."""
    found = json.loads(tool(app, "inspect_transactions", ext_id=ext_id))
    lines = found["transactions"][0]["journal_entry"].splitlines()
    entry = "\n".join(edit(lines)) + "\n"
    result = tool(app, "update_transaction", ext_id=ext_id, expected_revision=found["revision"], journal_entry=entry)
    assert not result.startswith("ERROR"), result


def replace_posting(lines, *postings):
    return [lines[0], *(f"    {p}" for p in postings), f"    {lines[2].split()[0]}"]


def held(app, folder, valuation=False, statement="2026-03-01,1200"):
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    write(folder, "b.csv", "2026-03-01,100,Tip,b1")
    (folder / "balances.csv").write_text(f"date,balance\n{statement}\n")
    svc = link(app, valuation=valuation)
    return svc, svc.run("hi")


def review(svc, run):
    (group,) = groups(run, DUPLICATE_CODE)
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])


def opening_date(app):
    (opening,) = [t for t in app.state.ctx.ledger.transactions() if t.tags.get("ext_id") == "hi:opening:reg"]
    return opening.date


def march_book(app):
    return ledger_balance(app.state.ctx.ledger, LEDGER, "USD", as_of=dt.date(2026, 3, 1))


EDITS = {
    "amount": lambda lines: replace_posting(lines, f"{LEDGER}  $50.00"),
    "account": lambda lines: replace_posting(lines, "assets:other  $100.00"),
    "split, less here": lambda lines: replace_posting(lines, f"{LEDGER}  $40.00", "assets:other  $60.00"),
}


@pytest.mark.parametrize("valuation", [False, True])
@pytest.mark.parametrize("edit", EDITS)
def test_an_edited_held_row_writes_no_opening_and_says_how_out(app, folder, valuation, edit):
    svc, run = held(app, folder, valuation)
    add_accounts(app.state.ctx, ["assets:other"])
    edit_row(app, "hi:reg:b1", EDITS[edit])
    review(svc, run)
    for _ in range(2):
        run = svc.run("hi")
        assert account(run)["opening"] is None and account(run)["valuations"] == 0
        assert account(run)["reconciled"] is False
        assert "hi:reg:b1" in account(run)["opening_stuck"]
    assert any("OPENING BALANCE NOT WRITTEN" in w and "$1,200.00" in w for w in run["warnings"]), run["warnings"]
    report = tool(app, "check_book")
    assert report.startswith("ERROR") and "OPENING BALANCE NOT WRITTEN" in report and "undo that change" in report
    (feed_link,) = app.state.ctx.sync.links("hi")
    assert "enter the opening yourself" in feed_link["opening_stuck"]


@pytest.mark.parametrize("valuation", [False, True])
def test_undoing_the_edit_releases_the_hold(app, folder, valuation):
    svc, run = held(app, folder, valuation)
    found = json.loads(tool(app, "inspect_transactions", ext_id="hi:reg:b1"))
    original = found["transactions"][0]["journal_entry"].splitlines()
    edit_row(app, "hi:reg:b1", EDITS["amount"])
    review(svc, run)
    assert account(svc.run("hi"))["opening_stuck"]
    edit_row(app, "hi:reg:b1", lambda _: original)
    run = svc.run("hi")
    assert account(run)["opening"] == "1000.00" and account(run)["reconciled"] is True
    assert "opening_stuck" not in account(run)
    assert "NOT WRITTEN" not in tool(app, "check_book")
    assert "opening_stuck" not in app.state.ctx.sync.links("hi")[0]
    run = svc.run("hi")
    assert account(run)["opening"] is None and march_book(app) == 1200


def add_opening(app, amount):
    accounts = ("equity:opening-balances", LEDGER) if amount > 0 else (LEDGER, "equity:opening-balances")
    result = tool(
        app,
        "add_transaction",
        date="2026-02-28",
        description="My opening",
        amount=abs(amount),
        from_account=accounts[0],
        to_account=accounts[1],
    )
    assert not result.startswith("ERROR"), result


def test_entering_the_opening_releases_the_hold_and_valuations_resume(app, folder):
    svc, run = held(app, folder, valuation=True)
    edit_row(app, "hi:reg:b1", EDITS["amount"])
    review(svc, run)
    assert account(svc.run("hi"))["opening_stuck"]
    add_opening(app, 1050)
    run = svc.run("hi")
    assert "opening_stuck" not in account(run)
    assert account(run)["opening"] is None and account(run)["valuations"] == 0
    assert account(run)["reconciled"] is True and march_book(app) == 1200
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,1200\n2026-04-01,1300\n")
    run = svc.run("hi")
    assert account(run)["valuations"] == 1 and account(run)["reconciled"] is True


def test_a_stuck_hold_survives_a_restart_and_stays_off_valuations(tmp_path, folder):
    settings = settings_on_disk(tmp_path)
    app = create_app(settings)
    TestClient(app)
    svc, run = held(app, folder, valuation=True)
    edit_row(app, "hi:reg:b1", EDITS["amount"])
    review(svc, run)
    svc.run("hi")
    app = create_app(settings)
    TestClient(app)
    run = app.state.ctx.sync.run("hi")
    assert account(run)["opening"] is None and account(run)["valuations"] == 0
    assert account(run)["opening_stuck"]
    assert "OPENING BALANCE NOT WRITTEN" in tool(app, "check_book")
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,1200\n2026-04-01,1300\n")
    run = app.state.ctx.sync.run("hi")
    assert account(run)["valuations"] == 0 and account(run)["reconciled"] is False


@pytest.mark.parametrize("valuation", [False, True])
def test_entries_that_cancel_before_the_statement_write_no_opening(app, folder, valuation):
    svc, run = held(app, folder, valuation)
    add_opening(app, 1000)
    add_opening(app, -1000)
    review(svc, run)
    run = svc.run("hi")
    assert account(run)["opening"] is None and account(run)["valuations"] == 0
    assert "did not come from this feed" in account(run)["opening_stuck"]
    assert march_book(app) == 200


def test_a_stuck_state_clears_when_book_and_statement_agree_on_a_later_statement_too(app, folder):
    svc, run = held(app, folder, statement="2026-03-01,150")
    edit_row(app, "hi:reg:b1", EDITS["amount"])
    review(svc, run)
    run = svc.run("hi")
    assert account(run)["reconciled"] is True and "opening_stuck" not in account(run)
    assert "NOT WRITTEN" not in tool(app, "check_book")


@pytest.mark.parametrize("valuation", [False, True])
@pytest.mark.parametrize(
    ("postings", "seeded", "on"),
    [
        ([f"{LEDGER}  $100.00  ; date:2026-04-01"], "1100.00", "2026-02-28"),
        ([f"{LEDGER}  $100.00  ; date:2026-02-01"], "1000.00", "2026-01-31"),
        ([f"{LEDGER}  $40.00", f"{LEDGER}  $60.00  ; date:2026-04-01"], "1060.00", "2026-02-28"),
        ([f"{LEDGER}  $40.00", f"{LEDGER}  $60.00"], "1000.00", "2026-02-28"),
    ],
)
def test_a_held_opening_goes_by_each_postings_date(app, folder, valuation, postings, seeded, on):
    svc, run = held(app, folder, valuation)
    edit_row(app, "hi:reg:b1", lambda lines: replace_posting(lines, *postings))
    review(svc, run)
    run = svc.run("hi")
    assert account(run)["opening"] == seeded and account(run)["valuations"] == 0
    assert account(run)["reconciled"] is True and "opening_stuck" not in account(run)
    assert opening_date(app) == on
    assert march_book(app) == 1200


def test_categorizing_a_held_row_still_seeds_the_opening(app, folder):
    svc, run = held(app, folder)
    add_accounts(app.state.ctx, ["expenses:tips"])
    edit_row(app, "hi:reg:b1", lambda lines: [*lines[:2], "    expenses:tips"])
    review(svc, run)
    assert account(svc.run("hi"))["opening"] == "1000.00"


@pytest.mark.parametrize(
    "edit",
    [
        lambda lines: [lines[0].replace("2026-03-01", "2026-03-05"), *lines[1:]],
        lambda lines: replace_posting(lines, f"{LEDGER}  $50.00"),
        lambda lines: replace_posting(lines, f"{LEDGER}  $40.00", f"{LEDGER}  $60.00"),
        EDITS["account"],
    ],
)
def test_editing_a_flagged_row_is_not_a_review(app, folder, edit):
    svc, run = held(app, folder)
    add_accounts(app.state.ctx, ["assets:other"])
    (row,) = flagged(run)
    edit_row(app, row, edit)
    for _ in range(2):
        run = svc.run("hi")
        assert flagged(run) == [row]
        assert account(run)["opening"] is None and "opening_stuck" not in account(run)
    assert "POSSIBLE DUPLICATES" in tool(app, "check_book")


def test_deleting_a_flagged_row_that_was_moved_still_clears_the_flag(app, folder):
    svc, run = held(app, folder)
    add_accounts(app.state.ctx, ["assets:other"])
    (row,) = flagged(run)
    edit_row(app, row, EDITS["account"])
    assert flagged(svc.run("hi")) == [row]
    remove(app, svc, row)
    run = svc.run("hi")
    assert flagged(run) == []
    assert "POSSIBLE DUPLICATES" not in tool(app, "check_book")


def test_a_source_change_keeps_the_hold_until_it_is_reviewed(app, folder):
    svc, run = held(app, folder)
    review(svc, run)
    write(folder, "b.csv", "2026-03-02,100,Tip,b1")
    run = svc.run("hi")
    assert account(run)["source_changed"] and account(run)["opening"] is None
    assert "different values" in account(run)["opening_stuck"]


def held_msat(app, folder, receipt, statement):
    for name in ("a", "b"):
        write(folder, f"{name}.csv", f"2026-03-01,{receipt} msat,Receipt,{name}")
    (folder / "balances.csv").write_text(f"date,balance,currency\n2026-03-01,{statement},BTC\n")
    svc = link(app, valuation=True)
    return svc, svc.run("hi")


def test_an_untouched_millisatoshi_row_is_not_read_as_edited(app, folder):
    # 1,001 msat is 0.00000001001 BTC, one place past hledger's JSON rounding; read rounded, both rows look edited.
    svc, run = held_msat(app, folder, 1001, "0.00000102002")
    review(svc, run)
    for _ in range(2):
        run = svc.run("hi")
        assert "opening_stuck" not in account(run) and account(run)["reconciled"] is True
    assert ledger_balance(app.state.ctx.ledger, LEDGER, "BTC") == Decimal("0.00000102002")


def test_a_one_millisatoshi_edit_keeps_the_hold(app, folder):
    svc, run = held_msat(app, folder, 1000, "0.00000102000")
    edit_row(app, "hi:reg:b", lambda lines: replace_posting(lines, f"{LEDGER}  0.00000001001 BTC"))
    review(svc, run)
    for _ in range(2):
        run = svc.run("hi")
        assert account(run)["opening"] is None and account(run)["valuations"] == 0
        assert account(run)["reconciled"] is False and "hi:reg:b" in account(run)["opening_stuck"]


def test_an_entry_whose_exact_amount_cant_be_read_keeps_the_hold_without_failing_sync(app, folder):
    svc, run = held(app, folder)
    review(svc, run)

    def disagree(transaction, rows):
        raise LedgerError("transaction exports disagree; cannot provide exact structured postings")

    with patch("tally_server.sync.journal_delta.structured_postings", disagree):
        run = svc.run("hi")
    assert run["status"] == "done", run
    assert account(run)["opening"] is None and account(run)["reconciled"] is False
    assert "can't be read" in account(run)["opening_stuck"]


def test_a_book_that_never_held_an_opening_has_no_stuck_warning(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,1200\n")
    svc = link(app)
    assert account(svc.run("hi"))["opening"] == "1100.00"
    run = svc.run("hi")
    assert "opening_stuck" not in account(run)
    assert not any("NOT WRITTEN" in w for w in run["warnings"])
    assert "NOT WRITTEN" not in tool(app, "check_book")
    assert "opening_stuck" not in app.state.ctx.sync.links("hi")[0]


def test_a_held_opening_survives_a_restart(tmp_path, folder):
    settings = settings_on_disk(tmp_path)
    app = create_app(settings)
    TestClient(app)
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    write(folder, "b.csv", "2026-03-01,100,Tip,b1")
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,1200\n")
    svc = link(app)
    run = svc.run("hi")
    (group,) = groups(run, DUPLICATE_CODE)
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    app = create_app(settings)
    TestClient(app)
    run = app.state.ctx.sync.run("hi")
    assert account(run)["opening"] == "1000.00"
    assert account(run)["reconciled"] is True


def test_a_held_opening_waits_for_every_open_row(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Pay,a1", "2026-03-02,7,Tea,a2")
    write(folder, "b.csv", "2026-03-01,100,Pay,b1")
    write(folder, "c.csv", "2026-03-02,7,Tea,c1")
    (folder / "balances.csv").write_text("date,balance\n2026-03-02,1214\n")
    svc = link(app, valuation=True)
    run = svc.run("hi")
    first, second = flagged(run)
    remove(app, svc, first)
    run = svc.run("hi")
    assert flagged(run) == [second]
    assert account(run)["opening"] is None and account(run)["valuations"] == 0
    remove(app, svc, second)
    run = svc.run("hi")
    assert account(run)["opening"] == "1107.00"
    assert account(run)["reconciled"] is True


def test_a_row_uploaded_while_held_counts_towards_the_opening(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    write(folder, "b.csv", "2026-03-01,100,Tip,b1")
    (folder / "balances.csv").write_text("date,balance\n2026-03-05,1210\n")
    svc = link(app)
    run = svc.run("hi")
    write(folder, "c.csv", "2026-03-03,10,Refund,c1", "2026-03-20,5,After the statement,c2")
    run = svc.run("hi")
    assert account(run)["opening"] is None
    (group,) = groups(run, DUPLICATE_CODE)
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    run = svc.run("hi")
    assert account(run)["opening"] == "1000.00"
    # Dated before the earliest row, whichever run wrote it.
    (opening,) = [t for t in app.state.ctx.ledger.transactions("tag:ext_id") if ":opening:" in t.tags["ext_id"]]
    assert opening.date == "2026-02-28"


def test_a_persons_own_opening_entry_ends_the_hold(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    write(folder, "b.csv", "2026-03-01,100,Tip,b1")
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,1200\n")
    svc = link(app, valuation=True)
    run = svc.run("hi")
    app.state.ctx.writer.append_transaction(
        "2026-02-28", "My opening", [(LEDGER, "$1000"), ("equity:opening-balances", "$-1000")]
    )
    (group,) = groups(run, DUPLICATE_CODE)
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    run = svc.run("hi")
    assert account(run)["opening"] is None
    assert account(run)["valuations"] == 0
    assert account(run)["reconciled"] is True
    assert book(app) == 1200


@pytest.mark.parametrize("valuation", [False, True])
def test_a_persons_entries_that_net_to_zero_still_end_the_hold(app, folder, valuation):
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    write(folder, "b.csv", "2026-03-01,100,Tip,b1")
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,1200\n")
    svc = link(app, valuation=valuation)
    run = svc.run("hi")
    writer = app.state.ctx.writer
    writer.append_transaction("2026-02-28", "My opening", [(LEDGER, "$1000"), ("equity:opening-balances", "$-1000")])
    writer.append_transaction("2026-04-01", "Withdrawal", [(LEDGER, "$-1000"), ("equity:unclassified", "$1000")])
    (group,) = groups(run, DUPLICATE_CODE)
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    run = svc.run("hi")
    assert account(run)["opening"] is None
    assert account(run)["valuations"] == 0
    assert account(run)["reconciled"] is True
    assert book(app) == 200
    assert ledger_balance(app.state.ctx.ledger, LEDGER, "USD", as_of=dt.date(2026, 3, 1)) == 1200


@pytest.mark.parametrize("restart", [False, True])
def test_a_hold_that_cleared_with_no_opening_to_write_stays_cleared(tmp_path, folder, restart):
    """No opening row marks the hold as done, so only the cleared state stops a later statement seeding one."""
    settings = settings_on_disk(tmp_path)
    app = create_app(settings)
    TestClient(app)
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    write(folder, "b.csv", "2026-03-01,100,Tip,b1")
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,200\n")
    svc = link(app)
    run = svc.run("hi")
    held = "SELECT opening_held FROM account_state WHERE external_id='reg'"
    assert app.state.ctx.db.one(held)["opening_held"] == 1
    (group,) = groups(run, DUPLICATE_CODE)
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    run = svc.run("hi")
    assert Decimal(account(run)["opening"]) == 0
    assert book(app) == 200
    assert app.state.ctx.db.one(held)["opening_held"] == 0
    if restart:
        app = create_app(settings)
        TestClient(app)
        svc = app.state.ctx.sync
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,1200\n")
    run = svc.run("hi")
    assert account(run)["opening"] is None
    assert account(run)["reconciled"] is False
    assert account(run)["delta"] == "1000.00"
    assert book(app) == 200


@pytest.mark.parametrize("valuation", [False, True])
def test_sync_s_own_balance_check_does_not_end_the_hold(app, folder, valuation):
    """A summed balance writes a $0 check on the account. It moves nothing, so it says nothing about an opening."""
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    write(folder, "b.csv", "2026-03-01,100,Tip,b1")
    svc = link(app, valuation=valuation)
    run = svc.run("hi")
    assert account(run)["reconciled"] is False
    assert "Balance check" in "".join(t.description for t in app.state.ctx.ledger.transactions())
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,1200\n")
    run = svc.run("hi")
    (group,) = groups(run, DUPLICATE_CODE)
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    run = svc.run("hi")
    assert Decimal(account(run)["opening"]) == 1000
    assert account(run)["valuations"] == 0
    assert account(run)["reconciled"] is True
    assert book(app) == 1200


def test_a_later_sync_with_an_overlap_holds_no_opening(app, folder):
    """Only a first sync has an opening to hold: a statement that arrives later still shows as a difference."""
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    svc = link(app)
    svc.run("hi")
    write(folder, "b.csv", "2026-03-01,100,Tip,b1")
    (folder / "balances.csv").write_text("date,balance\n2026-03-01,1200\n")
    run = svc.run("hi")
    (group,) = groups(run, DUPLICATE_CODE)
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    run = svc.run("hi")
    assert account(run)["opening"] is None
    assert account(run)["reconciled"] is False
    assert book(app) == 200


@pytest.mark.parametrize("statement", [100, 1100])
def test_deleting_a_duplicate_a_valuation_hid_shows_the_difference(app, folder, statement):
    """The valuation can cancel what's left exactly. That zero isn't a first sync, and an opening would hide it again."""
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    (folder / "balances.csv").write_text(f"date,balance\n2026-03-01,{statement}\n")
    svc = link(app, valuation=True)
    svc.run("hi")
    write(folder, "b.csv", "2026-03-01,100,Pay,b1")
    with patch("tally_server.sync.journal_delta._ImportedRows.overlap", return_value={}):
        svc.run("hi")
    run = svc.run("hi")
    assert account(run)["reconciled"] is False
    remove(app, svc, flagged(run)[0])
    run = svc.run("hi")
    assert account(run)["opening"] is None
    assert account(run)["valuations"] == 0
    assert account(run)["reconciled"] is False
    assert account(run)["delta"] == "100.00"
    assert book(app) == statement - 100


def test_rows_that_net_to_zero_are_not_a_first_sync(app, folder):
    write(folder, "a.csv", "2026-03-01,100,In,a1", "2026-03-02,-100,Out,a2")
    svc = link(app)
    svc.run("hi")
    (folder / "balances.csv").write_text("date,balance\n2026-03-02,500\n")
    run = svc.run("hi")
    assert account(run)["opening"] is None
    assert account(run)["reconciled"] is False
    assert book(app) == 0


def test_check_book_reports_an_open_flag_until_it_is_reviewed(app, folder):
    """A summed balance matches the book, so the flag is the only thing that can stop "reconciled" (#240)."""
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    svc = link(app)
    svc.run("hi")
    assert app.state.ctx.tools.check_book().startswith("Book checks passed")
    write(folder, "b.csv", "2026-03-01,100,Pay,b1")
    run = svc.run("hi")
    check = app.state.ctx.tools.check_book()
    assert check.startswith("ERROR")
    assert "POSSIBLE DUPLICATES" in check and LEDGER in check and "1 row(s)" in check
    (group,) = groups(run, DUPLICATE_CODE)
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    assert app.state.ctx.tools.check_book().startswith("Book checks passed")
    svc.run("hi")
    assert app.state.ctx.tools.check_book().startswith("Book checks passed")


def test_check_book_stops_reporting_a_flag_once_the_row_is_deleted_and_synced(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    svc = link(app)
    svc.run("hi")
    write(folder, "b.csv", "2026-03-01,100,Pay,b1")
    run = svc.run("hi")
    remove(app, svc, flagged(run)[0])
    svc.run("hi")
    assert "POSSIBLE DUPLICATES" not in app.state.ctx.tools.check_book()


def test_check_book_keeps_a_flag_in_the_book_it_belongs_to(app, folder):
    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    svc = link(app)
    svc.run("hi")
    write(folder, "b.csv", "2026-03-01,100,Pay,b1")
    svc.run("hi")
    db = app.state.ctx.db
    db.execute("UPDATE account_links SET book_id='other' WHERE external_id='reg'")
    assert "POSSIBLE DUPLICATES" not in app.state.ctx.tools.check_book()


def test_a_link_lists_its_open_flag_only_while_it_is_open(app, folder):
    def listed():
        return svc.links("hi")[0].get("possible_duplicates")

    write(folder, "a.csv", "2026-03-01,100,Pay,a1")
    svc = link(app)
    svc.run("hi")
    assert "possible_duplicates" not in svc.links("hi")[0]
    write(folder, "b.csv", "2026-03-01,100,Pay,b1")
    run = svc.run("hi")
    assert listed() == 1
    (group,) = groups(run, DUPLICATE_CODE)
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    assert "possible_duplicates" not in svc.links("hi")[0]
