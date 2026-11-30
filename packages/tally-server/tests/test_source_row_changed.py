"""A file correction to an imported row is reported, not silently skipped, and never changes the book (#212)."""

import datetime as dt
import json
import sqlite3
import time
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from tally_connectors.base import ExternalAccount, ExternalTxn
from tally_server.app import create_app
from tally_server.db.connection import Database
from tally_server.deletion import delete_transaction
from tally_server.settings import Settings
from tally_server.sync.journal_delta import _code_history, _repeats_a_code, ledger_balance
from tally_server.sync.service import MANUAL_ID

REGISTER = "date,amount,description,id\n2026-03-01,100,Payroll,p1\n2026-03-05,-20,Grocer,g1\n"
CODED = "skip 1\nfields date, amount, description, code\ndate-format %Y-%m-%d\naccount1 assets:filedrop\n"
PLAIN = "skip 1\nfields date, amount, description, _\ndate-format %Y-%m-%d\naccount1 assets:filedrop\n"
ACCOUNT = "assets:register"
CODE = "source_row_changed"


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


def upload(app, rules, register=REGISTER):
    svc = app.state.ctx.sync
    svc.add_manual_account(name="Register", ledger_account=ACCOUNT)
    slug = svc.manual_link(ACCOUNT)["external_id"]
    token = svc.stage_upload(slug, "only.csv", register.encode())
    svc.preview_import(slug, token, rules)
    svc.commit_import(slug, token)
    deadline = time.monotonic() + 10
    while MANUAL_ID in svc._active and time.monotonic() < deadline:
        time.sleep(0.02)
    assert MANUAL_ID not in svc._active
    (path,) = (svc.inbox_dir(MANUAL_ID) / slug).glob("*-only.csv")
    return path, slug


@pytest.fixture
def coded(app):
    return upload(app, CODED)


def edit(path, old, new):
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new))


def run(app):
    return app.state.ctx.sync.run(MANUAL_ID)


def account(result):
    (summary,) = result["accounts"]["accounts"]
    return summary


def group(result):
    found = [g for g in result["warning_groups"] if g["code"] == CODE and g["items"]]
    return found[0] if found else None


def needs(app, slug):
    row = app.state.ctx.db.one(
        "SELECT needs_reconciliation FROM account_state WHERE connector_id=? AND external_id=?", (MANUAL_ID, slug)
    )
    return row["needs_reconciliation"]


def journals(app):
    return {p: p.read_bytes() for p in app.state.ctx.ledger.journal_dir.rglob("*.journal")}


def review(app, result):
    g = group(result)
    app.state.ctx.sync.review_warnings(result["id"], g["group_key"], g["fingerprint"])


def test_a_changed_amount_names_the_row_and_both_values_on_every_sync(app, coded):
    path, slug = coded
    entries = journals(app)
    edit(path, "100,Payroll", "101,Payroll")
    for _ in range(2):
        result = run(app)
        (item,) = group(result)["items"]
        assert item["id"] == f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $101.00"
        assert group(result)["unreviewed_count"] == 1
        assert result["txns_new"] == 0 and account(result)["reconciled"] is False
    assert ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD") == 80
    changed = {p: b for p, b in journals(app).items() if entries.get(p) != b}
    assert all("assert" in p.name or "balance" in p.name for p in changed), changed.keys()


def test_a_changed_date_is_not_called_reconciled(app, coded):
    path, slug = coded
    change = "date 2026-03-01 to 2026-03-02"
    edit(path, "2026-03-01,100", "2026-03-02,100")
    result = run(app)
    summary = account(result)
    assert summary["reconciled"] is False and "delta" not in summary
    assert summary["source_changed"] == [f"{MANUAL_ID}:{slug}:p1: {change}"]
    assert needs(app, slug) == 1
    report = app.state.ctx.sync.refresh_by_account(ACCOUNT)
    assert f"SOURCE CHANGED, not applied by sync: {MANUAL_ID}:{slug}:p1: {change}" in report
    assert "ledger matches" not in report


def test_offsetting_amounts_are_both_named(app, coded):
    path, slug = coded
    edit(path, "100,Payroll", "95,Payroll")
    edit(path, "-20,Grocer", "-15,Grocer")
    result = run(app)
    assert sorted(item["id"] for item in group(result)["items"]) == [
        f"{MANUAL_ID}:{slug}:g1: amount $-20.00 to $-15.00",
        f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $95.00",
    ]
    assert account(result)["reconciled"] is False


def test_a_changed_amount_is_named_when_a_statement_balance_still_agrees(app, coded):
    path, slug = coded
    (path.parent / "balances.csv").write_text("date,balance\n2026-03-05,80\n")
    assert account(run(app))["reconciled"] is True
    edit(path, "100,Payroll", "101,Payroll")
    summary = account(run(app))
    assert summary["reconciled"] is False and "delta" not in summary
    assert summary["source_changed"] == [f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $101.00"]


def test_review_clears_the_flag_until_the_row_changes_again(app, coded):
    path, slug = coded
    edit(path, "2026-03-01,100", "2026-03-02,100")
    review(app, run(app))
    result = run(app)
    assert account(result)["reconciled"] is True and "source_changed" not in account(result)
    assert group(result)["reviewed"] and needs(app, slug) == 0
    assert "SOURCE CHANGED" not in app.state.ctx.sync.refresh_by_account(ACCOUNT)
    edit(path, "2026-03-02,100", "2026-03-03,100")
    result = run(app)
    (item,) = group(result)["items"]
    assert item["id"].endswith("date 2026-03-01 to 2026-03-03")
    assert group(result)["unreviewed_count"] == 1
    assert account(result)["reconciled"] is False and needs(app, slug) == 1


def test_putting_the_file_back_clears_the_warning(app, coded):
    path, slug = coded
    original = path.read_text()
    edit(path, "2026-03-01,100", "2026-03-02,100")
    assert group(run(app))
    path.write_text(original)
    result = run(app)
    assert group(result) is None and account(result)["reconciled"] is True and needs(app, slug) == 0


def test_unchanged_files_and_ignored_fields_stay_silent(app, coded):
    path, _ = coded
    result = run(app)
    assert group(result) is None and account(result)["reconciled"] is True
    edit(path, "Payroll", "Salary")  # descriptions are not recorded: a limitation in the release notes
    result = run(app)
    assert group(result) is None and account(result)["reconciled"] is True


def test_a_new_row_is_not_a_changed_row(app, coded):
    path, _ = coded
    path.write_text(path.read_text() + "2026-03-09,5,Refund,r1\n")
    result = run(app)
    assert result["txns_new"] == 1 and group(result) is None and account(result)["reconciled"] is True


def test_a_row_corrected_after_deletion_comes_back_without_this_warning(app, coded):
    path, slug = coded
    c = app.state.ctx
    found = json.loads(c.tools.inspect_transactions(ext_id=f"{MANUAL_ID}:{slug}:p1"))
    delete_transaction(c.sync, found["transactions"][0]["transaction_id"], found["revision"])
    edit(path, "100,Payroll", "101,Payroll")
    assert run(app)["txns_new"] == 1
    result = run(app)
    assert group(result) is None and account(result)["reconciled"] is True
    assert ledger_balance(c.ledger, ACCOUNT, "USD") == 81


def test_a_row_with_no_recorded_source_is_not_compared(app, coded):
    """Rows imported before #205 have no record. The balance check still catches a changed total."""
    path, _ = coded
    app.state.ctx.db.execute("DELETE FROM import_sources")
    edit(path, "2026-03-01,100", "2026-03-02,100")
    assert group(run(app)) is None


def test_a_no_id_row_is_left_to_the_balance_check(app):
    path, _ = upload(app, PLAIN)
    edit(path, "100,Payroll", "101,Payroll")
    result = run(app)
    assert group(result) is None
    assert account(result)["reconciled"] is False and account(result)["delta"] == "-100.00"


def test_the_run_page_shows_the_row_and_can_mark_it_reviewed(app, coded):
    path, slug = coded
    edit(path, "2026-03-01,100", "2026-03-02,100")
    result = run(app)
    client = TestClient(app, headers={"Authorization": "Bearer t"})
    page = client.get(f"/b/default/sync/runs/{result['id']}/status").text
    assert f"{MANUAL_ID}:{slug}:p1: date 2026-03-01 to 2026-03-02" in page
    assert "1 row changed in source" in page
    g = group(result)
    done = client.post(
        f"/b/default/sync/runs/{result['id']}/warnings/review",
        data={"group_key": g["group_key"], "expected_fingerprint": g["fingerprint"]},
    )
    assert done.status_code == 200 and account(run(app))["reconciled"] is True


def test_balance_check_off_still_warns(app, coded):
    path, slug = coded
    svc = app.state.ctx.sync
    svc.set_link(MANUAL_ID, slug, ledger_account=ACCOUNT, assert_balance=False)
    edit(path, "100,Payroll", "101,Payroll")
    result = run(app)
    assert group(result)["unreviewed_count"] == 1 and account(result)["reconciled"] is None


def add_file(path, name, text=None, rules=CODED):
    other = path.parent / name
    other.write_text(text or REGISTER.replace("100,Payroll", "101,Payroll"))
    (path.parent / f"{name}.rules").write_text(rules)
    return other


@pytest.mark.parametrize("name", ["2099-01-01-corrected.csv", "0000-corrected.csv"], ids=["later", "earlier"])
def test_a_correction_in_a_second_file_warns_in_either_name_order(app, coded, name):
    path, slug = coded
    entries = journals(app)
    add_file(path, name)
    for _ in range(2):
        result = run(app)
        (item,) = group(result)["items"]
        assert item["id"] == f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $101.00"
        assert result["txns_new"] == 0 and account(result)["reconciled"] is False and needs(app, slug)
    assert any("cross-file matches imported once" in w for w in result["warnings"])
    assert ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD") == 80
    changed = {p: b for p, b in journals(app).items() if entries.get(p) != b}
    assert all("assert" in p.name or "balance" in p.name for p in changed), changed.keys()


def test_a_second_files_changed_date_warns(app, coded):
    path, slug = coded
    add_file(path, "2099-01-01-corrected.csv", REGISTER.replace("2026-03-01", "2026-03-02"))
    (item,) = group(run(app))["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:p1: date 2026-03-01 to 2026-03-02"


def test_review_holds_until_a_second_file_changes_or_goes_away(app, coded):
    path, slug = coded
    other = add_file(path, "2099-01-01-corrected.csv")
    review(app, run(app))
    result = run(app)
    assert group(result)["unreviewed_count"] == 0 and not needs(app, slug)
    other.write_text(REGISTER.replace("100,Payroll", "102,Payroll"))
    result = run(app)
    assert group(result)["unreviewed_count"] == 1 and needs(app, slug)
    other.unlink()
    result = run(app)
    assert group(result) is None and account(result)["reconciled"] is True


def test_three_files_name_every_value(app, coded):
    path, slug = coded
    add_file(path, "2098-corrected.csv")
    add_file(path, "2099-corrected.csv", REGISTER.replace("100,Payroll", "102,Payroll"))
    add_file(path, "2100-corrected.csv", REGISTER.replace("100,Payroll", "101.00,Payroll"))
    (item,) = group(run(app))["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $101.00; amount $100.00 to $102.00"


def test_two_later_files_with_the_same_correction_name_it_once(app, coded):
    path, slug = coded
    add_file(path, "2099-01-01-corrected.csv")
    add_file(path, "2099-01-02-corrected.csv")
    (item,) = group(run(app))["items"]
    assert item["id"].count("amount") == 1


def test_identical_rows_across_files_stay_silent(app, coded):
    path, _ = coded
    add_file(path, "2099-01-01-again.csv", REGISTER.replace("100,", "100.00,"))
    result = run(app)
    assert group(result) is None and account(result)["reconciled"] is True
    assert any("cross-file matches imported once" in w for w in result["warnings"])


def test_files_that_disagree_at_first_import_warn_and_keep_one_review(app):
    svc = app.state.ctx.sync
    svc.add_manual_account(name="Second", ledger_account="assets:second")
    slug = svc.manual_link("assets:second")["external_id"]
    folder = svc.inbox_dir(MANUAL_ID) / slug
    folder.mkdir(parents=True, exist_ok=True)
    add_file(folder / "first-seen", "a.csv", REGISTER)
    add_file(folder / "first-seen", "b.csv")
    result = run(app)
    (item,) = group(result)["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $101.00"
    assert ledger_balance(app.state.ctx.ledger, "assets:second", "USD") == 80
    review(app, result)
    again = run(app)
    assert group(again)["unreviewed_count"] == 0 and again["txns_new"] == 0


def test_a_row_with_no_recorded_source_still_warns_when_its_files_disagree(app, coded):
    path, slug = coded
    db = app.state.ctx.db
    db.execute("DELETE FROM import_sources")
    add_file(path, "2099-01-01-corrected.csv")
    (item,) = group(run(app))["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $101.00"


REPEATED = "date,amount,description,id\n2026-03-01,100,Payroll,p1\n2026-03-01,-20,Payroll,p1\n"
SWAPPED = "date,amount,description,id\n2026-03-01,-20,Payroll,p1\n2026-03-01,100,Payroll,p1\n"


def test_a_second_export_that_swaps_repeated_codes_stays_silent(app):
    path, _ = upload(app, CODED, REPEATED)
    add_file(path, "2099-01-01-export.csv", SWAPPED)
    assert group(run(app)) is None


def test_a_real_change_to_a_repeated_code_in_a_second_file_warns(app):
    path, slug = upload(app, CODED, REPEATED)
    add_file(path, "2099-01-01-export.csv", REPEATED.replace("100,", "101,"))
    (item,) = group(run(app))["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $101.00"


def test_a_bank_code_ending_in_a_number_is_not_a_repeated_code(app):
    # TX-100 and TX-200 are the bank's own codes: TX-100 taking TX-200's values is a correction, not a swap.
    rows = "date,amount,description,id\n2026-03-01,100,Payroll,TX-100\n2026-03-01,81,Rent,TX-200\n"
    path, slug = upload(app, CODED, rows)
    add_file(path, "2099-01-01-corrected.csv", rows.replace("100,Payroll", "81,Payroll"))
    (item,) = group(run(app))["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:TX-100: amount $100.00 to $81.00"


@pytest.mark.parametrize("name", ["0000-corrected.csv", "2099-corrected.csv"])
def test_a_repeated_code_corrected_to_its_siblings_value_warns(app, name):
    # Same values, wrong number of each: the -20 row now appears twice, so this can't be the rows swapping places.
    path, slug = upload(app, CODED, REPEATED)
    add_file(path, name, REPEATED.replace("100,", "-20,"))
    result = run(app)
    (item,) = group(result)["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $-20.00"
    assert account(result)["reconciled"] is False


LITERAL = "date,amount,description,id\n2026-03-01,100,Payroll,TX\n2026-03-01,-20,Rent,TX-5\n"


@pytest.mark.parametrize("name", ["0000-corrected.csv", "2099-corrected.csv"])
def test_a_literal_code_shaped_like_a_position_is_its_own_code(app, name):
    path, slug = upload(app, CODED, LITERAL)
    add_file(path, name, LITERAL.replace("100,", "-20,"))
    (item,) = group(run(app))["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:TX: amount $100.00 to $-20.00"


@pytest.mark.parametrize("name", ["0000-export.csv", "2099-export.csv"])
def test_a_literal_code_landing_on_a_generated_id_is_never_a_swap(app, name):
    # The second TX becomes TX-2, the same ID as the other file's literal TX-2: different rows, not positions.
    rows = "date,amount,description,id\n2026-03-01,100,Payroll,TX\n2026-03-01,-20,Rent,TX\n"
    path, slug = upload(app, CODED, rows)
    add_file(path, name, "date,amount,description,id\n2026-03-01,-7,Fee,TX-2\n")
    (item,) = group(run(app))["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:TX-2: amount $-20.00 to $-7.00"


def test_a_swap_with_a_real_change_in_a_third_file_warns(app):
    path, slug = upload(app, CODED, REPEATED)
    add_file(path, "2099-01-01-export.csv", SWAPPED)
    add_file(path, "2099-01-02-export.csv", REPEATED.replace("100,", "101,"))
    ids = [i["id"] for i in group(run(app))["items"]]
    assert f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $-20.00; amount $100.00 to $101.00" in ids


@pytest.mark.parametrize(
    ("swap_name", "changed_name"),
    [("2099-a.csv", "2099-b.csv"), ("2099-b.csv", "2099-a.csv"), ("0000-a.csv", "2099-b.csv"), ("0000-a.csv", "0000-b.csv")],
    ids=["changed-last", "changed-between", "swap-first", "both-first"],
)  # fmt: skip
def test_a_swap_does_not_hide_a_third_file_with_a_different_count_of_rows(app, swap_name, changed_name):
    # Two files hold the same rows in a different order. The third has the same values, counted differently.
    path, slug = upload(app, CODED, REPEATED)
    add_file(path, swap_name, SWAPPED)
    add_file(path, changed_name, REPEATED.replace("100,", "-20,"))
    result = run(app)
    assert {i["id"] for i in group(result)["items"]} == {
        f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $-20.00",
        f"{MANUAL_ID}:{slug}:p1-2: amount $-20.00 to $100.00",
    }
    assert account(result)["reconciled"] is False
    assert group(run(app))["unreviewed_count"] == 2


@pytest.mark.parametrize("name", ["0000-corrected.csv", "2099-corrected.csv"])
def test_the_same_values_counted_differently_are_not_a_swap(app, name):
    rows = (
        "date,amount,description,id\n2026-03-01,100,Payroll,p1\n2026-03-01,-20,Payroll,p1\n2026-03-01,-20,Payroll,p1\n"
    )
    path, slug = upload(app, CODED, rows)
    add_file(path, name, rows.replace("-20,Payroll,p1\n2026-03-01,-20", "100,Payroll,p1\n2026-03-01,-20"))
    (item,) = group(run(app))["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:p1-2: amount $-20.00 to $100.00"


@pytest.mark.parametrize("name", ["0000-corrected.csv", "2099-corrected.csv"])
def test_literal_codes_with_offsetting_changes_both_warn(app, name):
    # The balance still comes to 80 and the values only trade places, but TX and TX-5 are different codes.
    path, slug = upload(app, CODED, LITERAL)
    add_file(path, name, LITERAL.replace("100,Payroll", "-20,Payroll").replace("-20,Rent", "100,Rent"))
    result = run(app)
    assert {i["id"] for i in group(result)["items"]} == {
        f"{MANUAL_ID}:{slug}:TX: amount $100.00 to $-20.00",
        f"{MANUAL_ID}:{slug}:TX-5: amount $-20.00 to $100.00",
    }
    assert account(result)["reconciled"] is False


def test_a_deleted_row_stays_held_when_only_a_later_file_differs(app, coded):
    path, slug = coded
    delete_row(app, f"{MANUAL_ID}:{slug}:p1")
    add_file(path, "2099-01-01-corrected.csv")
    result = run(app)
    assert group(result) is None and result["txns_new"] == 0
    assert any(g["code"] == "deleted_row_still_in_source" and g["items"] for g in result["warning_groups"])


def second_account(app):
    svc = app.state.ctx.sync
    svc.add_manual_account(name="Other", ledger_account="assets:other")
    slug = svc.manual_link("assets:other")["external_id"]
    token = svc.stage_upload(slug, "other.csv", REGISTER.encode())
    svc.preview_import(slug, token, CODED)
    svc.commit_import(slug, token)
    deadline = time.monotonic() + 10
    while MANUAL_ID in svc._active and time.monotonic() < deadline:
        time.sleep(0.02)
    return slug


def delete_row(app, ext):
    c = app.state.ctx
    found = json.loads(c.tools.inspect_transactions(ext_id=ext))
    delete_transaction(c.sync, found["transactions"][0]["transaction_id"], found["revision"])


def test_deleting_another_accounts_row_keeps_the_flag_until_review(app, coded):
    path, slug = coded
    other = second_account(app)
    edit(path, "2026-03-01,100", "2026-03-02,100")
    result = run(app)
    assert needs(app, slug) == 1
    delete_row(app, f"{MANUAL_ID}:{other}:p1")
    assert needs(app, slug) == 1
    assert app.state.ctx.sync.manual_link(ACCOUNT)["needs_reconciliation"] is True
    assert "books need review" in TestClient(app, cookies={"tally_token": "t"}).get(f"/accounts/{ACCOUNT}").text
    review(app, result)
    delete_row(app, f"{MANUAL_ID}:{other}:g1")
    assert needs(app, slug) == 0


def test_the_warning_does_not_claim_what_the_entry_now_holds(app, coded):
    path, _ = coded
    edit(path, "2026-03-01,100", "2026-03-02,100")
    message = group(run(app))["message"]
    assert "Sync did not apply" in message and "still hold" not in message


def test_a_row_removed_from_its_file_is_not_compared(app, coded):
    """A limitation in the README: exports often cover a rolling window, so a row dropping out is normal."""
    path, _ = coded
    (path.parent / "balances.csv").write_text("date,balance\n2026-03-05,80\n")
    run(app)
    edit(path, "2026-03-01,100,Payroll,p1\n", "")
    result = run(app)
    assert group(result) is None and account(result)["reconciled"] is True


ZEROED = ("2026-03-01,100,Payroll,p1\n", "2026-03-01,0,Payroll,p1\n")


def test_a_known_row_corrected_to_zero_warns_when_the_statement_still_agrees(app, coded):
    path, slug = coded
    (path.parent / "balances.csv").write_text("date,balance\n2026-03-05,80\n")
    run(app)
    before = journals(app)
    edit(path, *ZEROED)
    result = run(app)
    (item,) = group(result)["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $0.00"
    assert account(result)["reconciled"] is False and needs(app, slug) == 1
    assert result["txns_new"] == 0
    assert {p.name for p, b in journals(app).items() if before.get(p) != b} <= {"assertions.journal"}


def test_review_holds_a_zero_correction_and_restoring_the_row_clears_it(app, coded):
    path, slug = coded
    edit(path, *ZEROED)
    review(app, run(app))
    assert group(run(app))["unreviewed_count"] == 0
    edit(path, *reversed(ZEROED))
    assert group(run(app)) is None and needs(app, slug) == 0


@pytest.mark.parametrize("name", ["0000-corrected.csv", "2099-corrected.csv"])
def test_a_zero_correction_in_a_second_file_warns_in_either_name_order(app, coded, name):
    path, slug = coded
    add_file(path, name, REGISTER.replace("100,", "0,"))
    (item,) = group(run(app))["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $0.00"


@pytest.mark.parametrize(
    "names", [("2099-a.csv", "2099-b.csv"), ("2099-b.csv", "2099-a.csv")], ids=["real-first", "zero-first"]
)
def test_files_that_disagree_about_a_new_row_being_zero_warn(app, coded, names):
    path, slug = coded
    add_file(path, names[0], "date,amount,description,id\n2026-03-07,5,Fee,n1\n")
    add_file(path, names[1], "date,amount,description,id\n2026-03-07,0,Fee,n1\n2026-03-08,1,Tip,n2\n")
    result = run(app)
    (item,) = group(result)["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:n1: amount $5.00 to $0.00"
    assert result["txns_new"] == 2


@pytest.mark.parametrize("row", ["2026-03-02,0,Waived,z1\n", "2026-03-02,0,Waived,\n", "2026-03-02,0,Waived,p1\n"])
def test_a_new_zero_row_is_still_skipped(app, coded, row):
    path, _ = coded
    before = journals(app)
    path.write_text(path.read_text() + row)
    result = run(app)
    assert group(result) is None and result["txns_new"] == 0
    assert {p.name for p, b in journals(app).items() if before.get(p) != b} <= {"assertions.journal"}


def test_a_zero_row_in_the_first_import_does_not_shift_or_warn(app):
    rows = "date,amount,description,id\n2026-03-01,0,Waived,p1\n2026-03-01,100,Payroll,p1\n"
    path, _ = upload(app, CODED, rows)
    result = run(app)
    assert group(result) is None and result["txns_new"] == 0


def test_a_zero_correction_to_a_deleted_row_stays_silent(app, coded):
    path, slug = coded
    delete_row(app, f"{MANUAL_ID}:{slug}:p1")
    edit(path, *ZEROED)
    assert group(run(app)) is None


def test_a_file_of_only_zero_rows_says_it_was_skipped(app):
    rows = "date,amount,description,id\n2026-03-01,100,Payroll,p1\n"
    path, _ = upload(app, CODED, rows)
    edit(path, "100,", "0,")
    assert any("every row is zero" in w for w in run(app)["warnings"])


THREE = "2026-03-01,100,Payroll,p1\n", "2026-03-01,-20,Grocer,p1\n", "2026-03-01,5,Fee,p1\n"
HEADER = "date,amount,description,id\n"


@pytest.mark.parametrize("order", [(1, 0, 2), (2, 0, 1), (2, 1, 0)])
def test_reordering_rows_that_repeat_a_code_stays_silent(app, order):
    path, slug = upload(app, CODED, HEADER + "".join(THREE))
    (path.parent / "balances.csv").write_text("date,balance\n2026-03-01,85\n")
    run(app)
    path.write_text(HEADER + "".join(THREE[i] for i in order))
    result = run(app)
    assert group(result) is None and result["txns_new"] == 0
    assert account(result)["reconciled"] is True and needs(app, slug) == 0


@pytest.mark.parametrize("name", ["0000-export.csv", "2099-export.csv"])
def test_a_reordered_export_stays_silent_in_either_name_order(app, name):
    path, _ = upload(app, CODED, REPEATED)
    add_file(path, name, SWAPPED)
    assert group(run(app)) is None


def test_reordering_with_a_real_change_warns(app):
    path, slug = upload(app, CODED, HEADER + "".join(THREE))
    path.write_text(HEADER + THREE[1] + THREE[0] + THREE[2].replace("5,", "6,"))
    ids = [i["id"] for i in group(run(app))["items"]]
    assert f"{MANUAL_ID}:{slug}:p1-3: amount $5.00 to $6.00" in ids


def test_a_repeated_row_corrected_to_a_siblings_value_warns(app):
    path, slug = upload(app, CODED, REPEATED)
    edit(path, "100,", "-20,")
    (item,) = group(run(app))["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $-20.00"


def test_a_row_removed_from_a_repeated_code_warns_because_the_rest_shift(app):
    """A limitation in the README: a shifted row can't be told from a correction, so it warns rather than hides one."""
    path, slug = upload(app, CODED, REPEATED)
    edit(path, "2026-03-01,100,Payroll,p1\n", "")
    (item,) = group(run(app))["items"]
    assert item["id"] == f"{MANUAL_ID}:{slug}:p1: amount $100.00 to $-20.00"


@pytest.mark.parametrize(
    ("rows", "expected"),
    [
        ("2026-03-01,100,Payroll,p1\n2026-03-01,0,Payroll,p1\n", {"p1-2: amount $-20.00 to $0.00"}),
        ("2026-03-01,0,Payroll,p1\n2026-03-01,-20,Payroll,p1\n",
         {"p1: amount $100.00 to $-20.00", "p1-2: amount $-20.00 to $0.00"}),
    ],
)  # fmt: skip
def test_a_repeated_row_corrected_to_zero_warns(app, rows, expected):
    path, slug = upload(app, CODED, REPEATED)
    path.write_text(HEADER + rows)
    assert {i["id"] for i in group(run(app))["items"]} == {f"{MANUAL_ID}:{slug}:{e}" for e in expected}


def test_literal_codes_swapping_values_in_one_file_warn(app):
    # TX and TX-5 are the bank's own codes, so these rows really changed.
    path, slug = upload(app, CODED, LITERAL)
    path.write_text(LITERAL.replace("100,", "@,").replace("-20,", "100,").replace("@,", "-20,"))
    assert len(group(run(app))["items"]) == 2


@pytest.mark.parametrize("name", ["0000-zero.csv", "2099-zero.csv"])
def test_files_disagreeing_about_a_zero_row_are_not_a_reorder(app, name):
    # The wallet is already zero at import, so only the other posting changes and the recorded rows look unmoved.
    rules = (
        "skip 1\nfields date, wallet, fee, description, code\ndate-format %Y-%m-%d\n"
        "account1 assets:filedrop\namount1 %wallet USD\n"
        "account2 equity:unclassified\namount2 %fee USD\naccount3 equity:opening-balances\n"
    )
    header = "date,wallet,fee,description,code\n"
    original = header + "2026-03-01,0,5,Netzero,p1\n2026-03-01,80,0,Other,p2\n"
    path, slug = upload(app, rules, original)
    run(app)
    path.write_text(original.replace("0,5,Netzero", "0,0,Netzero"))
    other = path.parent / name
    other.write_text(header + "2026-03-02,0,0,Netzero,p1\n")
    other.with_name(f"{name}.rules").write_text(rules)
    for _ in range(2):
        result = run(app)
        (item,) = group(result)["items"]
        assert item["id"] == f"{MANUAL_ID}:{slug}:p1: date 2026-03-01 to 2026-03-02"
        assert account(result)["reconciled"] is False and result["txns_new"] == 0


def test_a_new_row_after_a_reorder_imports_without_a_warning(app):
    path, _ = upload(app, CODED, REPEATED)
    path.write_text(SWAPPED + "2026-03-01,5,Fee,p1\n")
    result = run(app)
    assert group(result) is None and result["txns_new"] == 1


PLUS, MINUS, FEE = "2026-03-01,100,Payroll,p1\n", "2026-03-01,-20,Payroll,p1\n", "2026-03-01,5,Fee,p1\n"
SHIFTED = "deleted_row_position_changed"


def _delete_row(app, slug, code):
    tools = app.state.ctx.tools
    found = json.loads(tools.inspect_transactions(ext_id=f"{MANUAL_ID}:{slug}:{code}"))
    delete_transaction(app.state.ctx.sync, found["transactions"][0]["transaction_id"], found["revision"])


def _codes(run):
    return {group["code"] for group in run.get("warning_groups", [])}


def _book(app):
    return ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD")


@pytest.mark.parametrize(
    "rows, code, replacement, kept",
    [
        ((PLUS, MINUS), "p1", (MINUS, PLUS), "-20"),
        ((PLUS, MINUS), "p1-2", (MINUS, PLUS), "100"),
        ((PLUS, MINUS, FEE), "p1-2", (FEE, PLUS, MINUS), "105"),
        ((PLUS, MINUS), "p1", (MINUS,), "-20"),
    ],
)
def test_a_sibling_moving_under_a_deleted_id_writes_nothing(app, rows, code, replacement, kept):
    path, slug = upload(app, CODED, HEADER + "".join(rows))
    svc = app.state.ctx.sync
    _delete_row(app, slug, code)
    assert svc.run(MANUAL_ID)["txns_new"] == 0 and _book(app) == Decimal(kept)

    path.write_text(HEADER + "".join(replacement))
    run = svc.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal(kept)
    assert SHIFTED in _codes(run) and CODE not in _codes(run)
    (account,) = run["accounts"]["accounts"]
    assert account["reconciled"] is True and not account.get("delta")


def test_a_correction_to_a_repeated_codes_deleted_row_is_held_and_named(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    svc = app.state.ctx.sync
    _delete_row(app, slug, "p1")
    path.write_text(HEADER + PLUS.replace("100", "150") + MINUS)
    run = svc.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("-20") and SHIFTED in _codes(run)
    item = next(i["id"] for g in run["warning_groups"] if g["code"] == SHIFTED for i in g["items"])
    assert item.endswith(":p1: amount $100.00 to $150.00")
    # The files now say something the book doesn't, so the account can't call itself reconciled.
    (account,) = run["accounts"]["accounts"]
    assert account["reconciled"] is False and account["delta"] == "150.00"


def test_a_correction_to_a_uniquely_coded_deleted_row_still_comes_back(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS.replace("p1", "g1"))
    svc = app.state.ctx.sync
    _delete_row(app, slug, "p1")
    path.write_text(HEADER + PLUS.replace("100", "150") + MINUS.replace("p1", "g1"))
    run = svc.run(MANUAL_ID)
    assert run["txns_new"] == 1 and _book(app) == Decimal("130") and SHIFTED not in _codes(run)


def test_a_second_deletion_of_the_same_code_stays_held_when_they_swap(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS + FEE)
    svc = app.state.ctx.sync
    _delete_row(app, slug, "p1")
    _delete_row(app, slug, "p1-2")
    path.write_text(HEADER + MINUS + PLUS + FEE)
    run = svc.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("5")
    (account,) = run["accounts"]["accounts"]
    assert account["reconciled"] is True


@pytest.mark.parametrize("name", ["0-first.csv", "z-last.csv"])
def test_a_second_file_in_either_name_order_writes_no_sibling_under_a_deleted_id(app, name):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    svc = app.state.ctx.sync
    _delete_row(app, slug, "p1")
    (path.parent / name).write_text(HEADER + MINUS + PLUS)
    run = svc.run(MANUAL_ID)
    assert run["status"] == "done" and run["txns_new"] == 0 and _book(app) == Decimal("-20")


def _reconciled(run):
    (account,) = run["accounts"]["accounts"]
    return account["reconciled"]


def test_a_feed_row_without_a_code_is_never_a_position():
    row = ExternalTxn(id="t1", posted=dt.date(2026, 3, 1), amount=Decimal("100"), payee="Payroll")
    assert not _repeats_a_code("simplefin", row, {""}, {"simplefin:t1", "simplefin:-2"})


def test_a_longer_code_sharing_a_prefix_does_not_make_a_code_repeat(app):
    other = MINUS.replace("p1", "p1-2x")
    path, slug = upload(app, CODED, HEADER + PLUS + other)
    _delete_row(app, slug, "p1")
    path.write_text(HEADER + PLUS.replace("100", "150") + other)
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 1 and _book(app) == Decimal("130") and SHIFTED not in _codes(run)


@pytest.mark.parametrize("literal", ["TX-5", "TX-2"])
def test_a_banks_own_code_spelled_like_a_position_does_not_make_a_code_repeat(app, literal):
    other = MINUS.replace("p1", literal)
    path, slug = upload(app, CODED, HEADER + PLUS.replace("p1", "TX") + other)
    _delete_row(app, slug, "TX")
    path.write_text(HEADER + PLUS.replace("p1", "TX").replace("100", "150") + other)
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 1 and _book(app) == Decimal("130") and SHIFTED not in _codes(run)


def test_a_literal_code_left_out_of_the_file_is_still_its_own_code(app):
    path, slug = upload(app, CODED, HEADER + PLUS.replace("p1", "TX") + MINUS.replace("p1", "TX-5"))
    _delete_row(app, slug, "TX")
    path.write_text(HEADER + PLUS.replace("p1", "TX").replace("100", "150"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 1 and _book(app) == Decimal("130") and SHIFTED not in _codes(run)


def test_a_deleted_literal_code_is_still_its_own_code(app):
    path, slug = upload(app, CODED, HEADER + PLUS.replace("p1", "TX") + MINUS.replace("p1", "TX-5"))
    _delete_row(app, slug, "TX")
    _delete_row(app, slug, "TX-5")
    path.write_text(HEADER + PLUS.replace("p1", "TX").replace("100", "150"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 1 and _book(app) == Decimal("150") and SHIFTED not in _codes(run)


def test_a_literal_code_taking_a_deleted_position_does_not_erase_the_repeat(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    _delete_row(app, slug, "p1")
    _delete_row(app, slug, "p1-2")
    path.write_text(HEADER + PLUS.replace("100", "150") + MINUS.replace("p1", "p1-2"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("0") and SHIFTED in _codes(run)


def test_a_literal_code_reusing_a_deleted_position_keeps_the_old_repeat(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    _delete_row(app, slug, "p1")
    _delete_row(app, slug, "p1-2")
    path.write_text(HEADER + MINUS.replace("p1", "p1-2").replace("-20", "-30"))
    assert app.state.ctx.sync.run(MANUAL_ID)["txns_new"] == 1 and _book(app) == Decimal("-30")
    path.write_text(HEADER + MINUS)
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("-30") and SHIFTED in _codes(run)


def test_deleting_the_literal_code_at_a_position_keeps_the_old_repeat(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    _delete_row(app, slug, "p1")
    _delete_row(app, slug, "p1-2")
    literal = MINUS.replace("p1", "p1-2").replace("-20", "-30")
    path.write_text(HEADER + literal)
    assert app.state.ctx.sync.run(MANUAL_ID)["txns_new"] == 1 and _book(app) == Decimal("-30")
    _delete_row(app, slug, "p1-2")
    assert _book(app) == Decimal("0")
    path.write_text(HEADER + MINUS)
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("0") and SHIFTED in _codes(run)
    path.write_text(HEADER + literal)
    assert app.state.ctx.sync.run(MANUAL_ID)["txns_new"] == 0 and _book(app) == Decimal("0")


@pytest.mark.parametrize(
    "source, tombstone, repeated",
    [("p-2", "p", {"p"}), ("p", "p-2", {"p"}), (None, "p", {"p"}), ("p", None, {"p"}), ("p-2", "p-2", set())],
)
def test_either_record_of_an_id_can_show_a_repeat(source, tombstone, repeated):
    account = ExternalAccount(
        id="a", institution="i", name="n", currency="USD", balance=Decimal(0), balance_date=dt.date(2026, 3, 1)
    )
    sources, tombstones = {"c:p-2": {"base_id": source}}, {"c:p-2": {"base_id": tombstone}}
    assert _code_history("c", account, {"c:p-2"}, sources, tombstones) == (repeated, set())


def test_a_position_still_imported_keeps_the_code_repeating(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    _delete_row(app, slug, "p1")
    path.write_text(HEADER + PLUS.replace("100", "150"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("-20") and SHIFTED in _codes(run)


@pytest.mark.parametrize("name", ["0-first.csv", "z-last.csv"])
def test_a_file_numbering_an_id_as_a_position_wins_over_one_calling_it_a_code(app, name):
    rows = HEADER + PLUS.replace("p1", "TX") + MINUS.replace("p1", "TX-2")
    path, slug = upload(app, CODED, rows)
    _delete_row(app, slug, "TX")
    corrected = PLUS.replace("p1", "TX").replace("100", "150")
    (path.parent / name).write_text(HEADER + corrected + MINUS.replace("p1", "TX"))
    path.write_text(HEADER + corrected + MINUS.replace("p1", "TX-2"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and SHIFTED in _codes(run) and _book(app) == Decimal("-20")


def test_a_zero_row_numbered_at_a_literal_id_makes_the_code_repeat(app):
    rows = HEADER + PLUS.replace("p1", "TX") + MINUS.replace("p1", "TX-2")
    path, slug = upload(app, CODED, rows)
    _delete_row(app, slug, "TX")
    corrected = HEADER + PLUS.replace("p1", "TX").replace("100", "150") + MINUS.replace("p1", "TX-2")
    path.write_text(corrected + "2026-03-01,0,Payroll,TX\n")
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("-20") and SHIFTED in _codes(run)


def test_a_literal_zero_row_at_a_numbered_id_does_not_erase_the_repeat(app):
    path, slug = upload(app, CODED, HEADER + PLUS.replace("p1", "TX") + MINUS.replace("p1", "TX-2"))
    _delete_row(app, slug, "TX")
    corrected = PLUS.replace("p1", "TX").replace("100", "150")
    path.write_text(HEADER + corrected + MINUS.replace("p1", "TX") + "2026-03-01,0,Payroll,TX-2\n")
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("-20") and SHIFTED in _codes(run)


def test_a_zero_row_numbered_after_a_code_makes_it_repeat(app):
    path, slug = upload(app, CODED, HEADER + PLUS.replace("p1", "TX"))
    _delete_row(app, slug, "TX")
    corrected = PLUS.replace("p1", "TX").replace("100", "150")
    path.write_text(HEADER + corrected + "2026-03-01,0,Payroll,TX\n")
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("0") and SHIFTED in _codes(run)


def test_a_deleted_row_keeps_its_code_after_its_source_record_is_gone(app):
    path, slug = upload(app, CODED, HEADER + PLUS.replace("p1", "TX") + MINUS.replace("p1", "TX-5"))
    _delete_row(app, slug, "TX")
    _delete_row(app, slug, "TX-5")
    app.state.ctx.db.execute("DELETE FROM import_sources")
    path.write_text(HEADER + PLUS.replace("p1", "TX").replace("100", "150"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 1 and _book(app) == Decimal("150") and SHIFTED not in _codes(run)


def test_a_row_with_no_source_record_still_counts_by_its_spelling(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    app.state.ctx.db.execute("DELETE FROM import_sources WHERE ext_txn_id LIKE '%p1-2'")
    _delete_row(app, slug, "p1")
    path.write_text(HEADER + PLUS.replace("100", "150"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("-20") and SHIFTED in _codes(run)


def test_a_deleted_row_with_no_source_record_still_counts_by_its_spelling(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    app.state.ctx.db.execute("DELETE FROM import_sources WHERE ext_txn_id LIKE '%p1-2'")
    _delete_row(app, slug, "p1")
    _delete_row(app, slug, "p1-2")
    path.write_text(HEADER + PLUS.replace("100", "150"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("0") and SHIFTED in _codes(run)


def test_a_source_record_counts_with_its_entry_gone_from_the_book():
    account = ExternalAccount(
        id="a", institution="i", name="n", currency="USD", balance=Decimal(0), balance_date=dt.date(2026, 3, 1)
    )
    assert _code_history("c", account, set(), {"c:b-2": {"base_id": "b"}, "c:d-2": {"base_id": None}}, {}) == (
        {"b"},
        {"c:d-2"},
    )


def test_a_longer_code_from_before_codes_were_kept_does_not_make_a_code_repeat(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS.replace("p1", "p1-2x"))
    _delete_row(app, slug, "p1")
    _forget_recorded_codes(app)
    path.write_text(HEADER + PLUS.replace("100", "150"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 1 and _book(app) == Decimal("130") and SHIFTED not in _codes(run)


def _forget_recorded_codes(app):
    for table in ("import_sources", "deleted_imports"):
        app.state.ctx.db.execute(f"UPDATE {table} SET base_id=NULL")


def test_a_row_from_before_codes_were_kept_is_cleared_by_the_file(app):
    path, slug = upload(app, CODED, HEADER + PLUS.replace("p1", "TX") + MINUS.replace("p1", "TX-5"))
    _delete_row(app, slug, "TX")
    _forget_recorded_codes(app)
    path.write_text(HEADER + PLUS.replace("p1", "TX").replace("100", "150") + MINUS.replace("p1", "TX-5"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 1 and _book(app) == Decimal("130") and SHIFTED not in _codes(run)


def test_a_row_from_before_codes_were_kept_holds_when_the_file_does_not_say(app):
    path, slug = upload(app, CODED, HEADER + PLUS.replace("p1", "TX") + MINUS.replace("p1", "TX-5"))
    _delete_row(app, slug, "TX")
    _forget_recorded_codes(app)
    path.write_text(HEADER + PLUS.replace("p1", "TX").replace("100", "150"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("-20") and SHIFTED in _codes(run)


def test_a_deleted_row_from_before_codes_were_kept_holds_when_the_file_does_not_say(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    _delete_row(app, slug, "p1")
    _delete_row(app, slug, "p1-2")
    _forget_recorded_codes(app)
    path.write_text(HEADER + PLUS.replace("100", "150"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("0") and SHIFTED in _codes(run)


def test_a_row_recovered_after_a_crash_keeps_its_code(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    db = app.state.ctx.db
    key = f"{MANUAL_ID}:{slug}:p1-2"
    (txn_file,) = [
        p.relative_to(app.state.ctx.ledger.journal_dir)
        for p in app.state.ctx.ledger.journal_dir.rglob("*.journal")
        if key in p.read_text()
    ]
    # Split the entry's own file: joined files run into each other in whatever order the filesystem lists them.
    (entry,) = [e for e in (app.state.ctx.ledger.journal_dir / txn_file).read_text().split("\n\n") if key in e]
    db.execute("DELETE FROM import_sources WHERE ext_txn_id=?", (key,))
    db.execute(
        "INSERT INTO pending_import_sources(book_id,connector_id,ext_txn_id,posted,amount,currency,journal_file,entry,"
        "base_id) VALUES(?,?,?,?,?,?,?,?,?)",
        (app.state.ctx.book_id, MANUAL_ID, key, "2026-03-01", "-20", "USD", str(txn_file), entry.strip(), f"{slug}:p1"),
    )
    app.state.ctx.sync.recover_ownership()
    row = db.one("SELECT base_id FROM import_sources WHERE ext_txn_id=?", (key,))
    assert row["base_id"] == f"{slug}:p1"


def test_an_existing_database_gains_the_code_columns(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    for table in ("import_sources", "pending_import_sources", "deleted_imports"):
        old.execute(f"CREATE TABLE {table}(book_id TEXT, connector_id TEXT, ext_txn_id TEXT)")
    old.commit()
    old.close()
    db = Database(str(path))
    for table in ("import_sources", "pending_import_sources", "deleted_imports"):
        assert "base_id" in {r["name"] for r in db.query(f"PRAGMA table_info({table})")}


def test_a_code_still_repeats_after_every_other_row_of_it_was_deleted(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    _delete_row(app, slug, "p1")
    _delete_row(app, slug, "p1-2")
    path.write_text(HEADER + PLUS.replace("100", "150"))
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("0") and SHIFTED in _codes(run)
    assert "Opening balance" not in "".join(p.read_text() for p in app.state.ctx.ledger.journal_dir.rglob("*.journal"))


def _valued_book_emptied_then_corrected(app, statement=None):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    svc = app.state.ctx.sync
    app.state.ctx.tools.add_account("income:unrealized")
    svc.set_link(MANUAL_ID, slug, valuation_account="income:unrealized")
    _delete_row(app, slug, "p1")
    _delete_row(app, slug, "p1-2")
    path.write_text(HEADER + PLUS.replace("100", "150"))
    if statement:
        (path.parent / "balances.csv").write_text(f"date,balance\n{statement}\n")
    return svc.run(MANUAL_ID), slug


def _journal(app):
    return "".join(p.read_text() for p in app.state.ctx.ledger.journal_dir.rglob("*.journal"))


def test_a_held_row_books_no_valuation_adjustment(app):
    run, _ = _valued_book_emptied_then_corrected(app)
    assert run["txns_new"] == 0 and _book(app) == Decimal("0") and SHIFTED in _codes(run)
    assert "Valuation adjustment" not in _journal(app)
    (account,) = run["accounts"]["accounts"]
    assert account["reconciled"] is False and account["delta"] == "150.00"


def test_a_statement_balance_books_no_adjustment_over_a_held_row(app):
    # Without the statement the balance is only the sum of the rows, which books no adjustment for its own reason (#234).
    run, _ = _valued_book_emptied_then_corrected(app, statement="2026-03-01,150")
    assert run["txns_new"] == 0 and _book(app) == Decimal("0") and SHIFTED in _codes(run)
    assert "Valuation adjustment" not in _journal(app)
    (account,) = run["accounts"]["accounts"]
    assert account["valuations"] == 0 and account["reconciled"] is False and account["delta"] == "150.00"


def test_a_real_correction_added_by_hand_reconciles_with_no_adjustment(app):
    _, slug = _valued_book_emptied_then_corrected(app)
    tools = app.state.ctx.tools
    written = tools.import_transaction(
        ext_id=f"{MANUAL_ID}:{slug}:p1-fixed",
        date="2026-03-01",
        description="Payroll",
        postings=[{"account": ACCOUNT, "amount": "150"}, {"account": "income:unrealized"}],
    )
    assert not written.startswith("ERROR"), written
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert _book(app) == Decimal("150") and _reconciled(run) and "Valuation adjustment" not in _journal(app)


def test_a_code_that_starts_repeating_in_the_file_holds_its_deleted_row(app):
    path, slug = upload(app, CODED, HEADER + PLUS)
    _delete_row(app, slug, "p1")
    path.write_text(HEADER + MINUS + PLUS)
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 1 and _book(app) == Decimal("100") and SHIFTED in _codes(run)


def test_a_deleted_row_with_an_unknown_source_does_not_make_a_reorder(app):
    path, slug = upload(app, CODED, HEADER + PLUS + MINUS)
    _delete_row(app, slug, "p1")
    app.state.ctx.db.execute("UPDATE deleted_imports SET source_known=0")
    path.write_text(HEADER + MINUS + PLUS)
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and CODE in _codes(run)


def test_one_copy_in_the_file_accounts_for_only_one_deleted_row(app):
    path, slug = upload(app, CODED, HEADER + PLUS + PLUS + MINUS + FEE)
    _delete_row(app, slug, "p1")
    _delete_row(app, slug, "p1-2")
    path.write_text(HEADER + MINUS + FEE + PLUS)
    run = app.state.ctx.sync.run(MANUAL_ID)
    (account,) = run["accounts"]["accounts"]
    assert run["txns_new"] == 0 and _book(app) == Decimal("-15") and not account.get("delta")


def test_a_copy_still_at_its_own_deleted_id_is_not_counted_for_another(app):
    path, slug = upload(app, CODED, HEADER + PLUS + PLUS + MINUS)
    _delete_row(app, slug, "p1")
    _delete_row(app, slug, "p1-2")
    path.write_text(HEADER + MINUS + PLUS)
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("-20") and _reconciled(run)


def test_deleting_one_of_two_identical_rows_leaves_the_other_counted(app):
    _, slug = upload(app, CODED, HEADER + PLUS + PLUS)
    _delete_row(app, slug, "p1")
    run = app.state.ctx.sync.run(MANUAL_ID)
    assert run["txns_new"] == 0 and _book(app) == Decimal("100") and _reconciled(run)
