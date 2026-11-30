"""Accepted uploads retain identity and only get the result of a run which covered them."""

import datetime as dt
import json
import os
import subprocess
import sys
import threading
import time
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tally_server.app import create_app
from tally_server.errors import ApiError
from tally_server.settings import Settings
from tally_server.sync.journal_delta import ledger_balance
from tally_server.sync.service import SyncService

RULES = "skip 1\nfields date, amount, description, id\ndate-format %Y-%m-%d\naccount1 assets:filedrop\ncode %id\n"
ACCOUNT = "assets:checking"


@pytest.fixture
def service(tmp_path):
    app = create_app(
        Settings(
            token="t",
            journal_dir=tmp_path / "journal",
            db_path=str(tmp_path / "db.sqlite"),
            secrets_dir=tmp_path / "secrets",
            inbox_dir=tmp_path / "inbox",
            git_commit=False,
            scheduler="off",
            today=dt.date(2026, 12, 31),
        )
    )
    svc = app.state.ctx.sync
    svc.add_manual_account(name="Checking", ledger_account=ACCOUNT)
    return app, svc, svc.manual_link(ACCOUNT)["external_id"]


def stage(svc, slug, number):
    name = svc.stage_upload(
        slug, "quarter.csv", f"date,amount,description,id\n2026-{number:02d}-15,10,Deposit,ref-{number}\n".encode()
    )
    svc.preview_import(slug, name, RULES)
    return name


def settled(svc, slug):
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        rows = svc.import_history(slug)
        if "manual" not in svc._active and all(r["status"] != "processing" for r in rows):
            return rows
        time.sleep(0.02)
    raise AssertionError("import did not settle")


def test_four_quarters_repeated_upload_and_retained_source_history(service):
    app, svc, slug = service
    tools = app.state.ctx.tools
    tools.add_account("income:salary")
    for number in (1, 4, 7, 10):
        name = stage(svc, slug, number)
        svc.commit_import(slug, name)
        rows = settled(svc, slug)
        assert rows[0]["status"] in ("completed", "completed_with_warnings")
        if number == 1:
            inspected = json.loads(tools.inspect_transactions("Deposit"))
            result = tools.categorize_transaction(
                inspected["transactions"][0]["transaction_id"],
                inspected["revision"],
                "equity:unclassified",
                "income:salary",
            )
            assert not result.startswith("ERROR")
    assert len(rows) == 4 and len({r["file_name"] for r in rows}) == 4
    assert ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD") == Decimal(40)
    before = svc.list_runs(100)
    svc.commit_import(slug, name)  # same accepted token is idempotent
    assert len(svc.list_runs(100)) == len(before)
    overlap = stage(svc, slug, 10)
    svc.commit_import(slug, overlap)
    rows = settled(svc, slug)
    assert len(rows) == 5 and rows[0]["status"] == "completed_with_warnings"
    assert ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD") == Decimal(40)
    assert ledger_balance(app.state.ctx.ledger, "income:salary", "USD") == Decimal(-10)
    assert all(r["source_available"] for r in rows)
    assert all("txns_new" not in r for r in rows)
    legacy = svc.inbox_dir("manual") / slug / "legacy.csv"
    legacy.write_text("date,amount,description\n")
    old = svc.import_history(slug)[-1]
    assert old["status"] == "retained" and old["submitted_at"] is None and old["run_id"] is None


def test_pending_budget_and_partial_file_move_recovery(service, monkeypatch):
    app, svc, slug = service
    name = stage(svc, slug, 1)
    replace = os.replace

    def fail_csv(source, target):
        if Path(source).name == name:
            raise OSError("simulated crash after rules move")
        return replace(source, target)

    monkeypatch.setattr(os, "replace", fail_csv)
    with pytest.raises(ApiError, match="retry"):
        svc.commit_import(slug, name)
    assert svc.import_history(slug)[0]["status"] == "failed"
    monkeypatch.setattr(os, "replace", replace)
    svc.ctx.settings.sync_daily_budget = 0
    assert svc.retry_import(svc.import_history(slug)[0]["id"]) is None
    row = svc.import_history(slug)[0]
    assert row["status"] == "pending" and row["source_available"]
    assert row["run_id"] is None
    svc.ctx.settings.sync_daily_budget = 20
    svc.retry_import(row["id"])
    assert settled(svc, slug)[0]["status"] == "completed_with_warnings"


def test_upload_after_snapshot_waits_for_a_later_run(service, monkeypatch):
    _, svc, slug = service
    first, second = stage(svc, slug, 1), stage(svc, slug, 4)
    captured, proceed = threading.Event(), threading.Event()
    original = svc._stage

    def pause(connector_id, snapshot):
        captured.set()
        assert proceed.wait(5)
        return original(connector_id, snapshot)

    monkeypatch.setattr(svc, "_stage", pause)
    run = svc.commit_import(slug, first)
    assert captured.wait(5)
    assert svc.commit_import(slug, second) is None
    assert svc.import_history(slug)[0]["status"] == "pending"
    proceed.set()
    rows = settled(svc, slug)
    assert rows[0]["status"] == "pending" and rows[0]["run_id"] is None
    assert rows[1]["run_id"] == run["id"]
    monkeypatch.setattr(svc, "_stage", original)
    svc.retry_import(rows[0]["id"])
    rows = settled(svc, slug)
    assert rows[0]["run_id"] != run["id"] and rows[1]["run_id"] == run["id"]
    assert all(r["status"] == "completed_with_warnings" for r in rows)


def test_interrupted_import_restart_and_book_scoped_history(service):
    app, svc, slug = service
    svc.ctx.settings.sync_daily_budget = 0
    svc.commit_import(slug, stage(svc, slug, 1))
    row = svc.import_history(slug)[0]
    run_id = svc.db.execute(
        "INSERT INTO sync_runs(connector_id,started_at,status) VALUES('manual','2026-01-01','running')"
    ).lastrowid
    svc.db.execute("UPDATE statement_imports SET status='processing',run_id=? WHERE id=?", (run_id, row["id"]))
    restarted = SyncService(svc.ctx)
    assert restarted.import_history(slug)[0]["status"] == "failed"
    assert restarted.get_run(run_id)["status"] == "failed"
    other = svc.ctx.books.create("Other")
    api = TestClient(app, headers={"Authorization": "Bearer t"})
    assert (
        api.get("/v1/books/default/statement-imports", params={"account": ACCOUNT}).json()["imports"][0]["id"]
        == row["id"]
    )
    assert api.post(f"/v1/books/{other['id']}/statement-imports/{row['id']}/retry").status_code == 404
    scoped = svc.for_book(svc.ctx)
    scoped.allowed_book_ids = {"default"}
    other_ctx = svc.ctx.for_book(other["id"])
    other_ctx.sync.add_manual_account(name="Other checking", ledger_account=ACCOUNT)
    with pytest.raises(ApiError, match="outside"):
        scoped.retry_import(row["id"])
    assert svc.import_history(slug)[0]["status"] == "failed"


def test_failed_snapshot_retries_and_deleted_empty_account_drops_metadata(service, monkeypatch):
    from tally_connectors.base import ConnectorError
    from tally_connectors.filedrop.connector import FiledropConnector
    from tally_server.deletion import delete_account

    _, svc, slug = service
    original = FiledropConnector.fetch

    def fail(*args, **kwargs):
        raise ConnectorError("synthetic parse failure")

    monkeypatch.setattr(FiledropConnector, "fetch", fail)
    svc.commit_import(slug, stage(svc, slug, 1))
    row = settled(svc, slug)[0]
    assert row["status"] == "failed"
    monkeypatch.setattr(FiledropConnector, "fetch", original)
    svc.retry_import(row["id"])
    assert settled(svc, slug)[0]["status"] == "completed_with_warnings"
    svc.rename_account(ACCOUNT, "assets:renamed")
    assert svc.import_history(slug)[0]["id"] == row["id"]
    svc.add_manual_account(name="Empty", ledger_account="assets:empty")
    empty_slug = svc.manual_link("assets:empty")["external_id"]
    svc.ctx.settings.sync_daily_budget = 0
    svc.commit_import(empty_slug, stage(svc, empty_slug, 4))
    empty_id = svc.import_history(empty_slug)[0]["id"]
    delete_account(svc, "assets:empty", "assets:empty")
    assert svc.db.one("SELECT 1 FROM statement_imports WHERE id=?", (empty_id,)) is None
    assert svc.db.one("SELECT 1 FROM statement_imports WHERE id=?", (row["id"],))


@pytest.mark.parametrize("change_rules", [False, True])
def test_changed_pending_source_is_not_reported_as_failed(service, change_rules):
    app, svc, slug = service
    svc.commit_import(slug, stage(svc, slug, 1))
    settled(svc, slug)
    svc.ctx.settings.sync_daily_budget = 0
    name = stage(svc, slug, 4)
    svc.commit_import(slug, name)
    folder = svc.inbox_dir("manual") / slug
    if change_rules:
        (folder / (name + ".rules")).write_text(RULES + "amount 999\n")
    else:
        path = folder / name
        path.write_text(path.read_text().replace(",10,", ",999,"))
    svc.ctx.settings.sync_daily_budget = 20
    assert svc.run("manual", wait=True)["status"] == "done"
    row = svc.import_history(slug)[0]
    assert row["status"] == "source_changed"
    assert "read the current files" in row["message"]
    assert ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD") == Decimal(1009)
    with pytest.raises(ApiError, match="new import"):
        svc.retry_import(row["id"])
    revised = svc.stage_upload(slug, "revised.csv", (folder / name).read_bytes())
    svc.preview_import(slug, revised, (folder / (name + ".rules")).read_text())
    svc.commit_import(slug, revised)
    rows = settled(svc, slug)
    assert rows[0]["status"] == "completed_with_warnings"
    assert rows[1]["status"] == "source_changed"
    assert ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD") == Decimal(1009)


def test_uploads_and_balances_do_not_wait_for_slow_snapshot_parsing(service, monkeypatch):
    from tally_connectors.filedrop.connector import FiledropConnector

    app, svc, slug = service
    first = stage(svc, slug, 1)
    parsing, proceed = threading.Event(), threading.Event()
    fetch = FiledropConnector.fetch
    captured_paths = []

    def paused(connector, *args, **kwargs):
        captured_paths.append(connector.dir)
        parsing.set()
        assert proceed.wait(10)
        return fetch(connector, *args, **kwargs)

    monkeypatch.setattr(FiledropConnector, "fetch", paused)
    run = svc.commit_import(slug, first)
    assert parsing.wait(5)
    try:
        second = stage(svc, slug, 4)
        assert svc.commit_import(slug, second) is None
        assert svc.record_balance(slug, dt.date(2026, 12, 31), Decimal(20)) is None
        assert svc.import_history(slug)[0]["status"] == "pending"
        assert captured_paths[0] != svc.inbox_dir("manual")
    finally:
        proceed.set()
    rows = settled(svc, slug)
    assert rows[0]["status"] == "pending" and rows[0]["run_id"] is None
    assert rows[1]["run_id"] == run["id"]
    assert ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD") == Decimal(10)
    assert not captured_paths[0].exists()
    monkeypatch.setattr(FiledropConnector, "fetch", fetch)
    svc.retry_import(rows[0]["id"])
    assert settled(svc, slug)[0]["status"] == "completed"
    assert ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD") == Decimal(20)


def test_empty_statement_completes_without_seeding_opening_balance(service):
    app, svc, slug = service
    name = svc.stage_upload(slug, "quiet.csv", b"date,amount,description,id\n")
    svc.preview_import(slug, name, RULES)
    svc.commit_import(slug, name)
    row = settled(svc, slug)[0]
    assert row["status"] == "completed_empty"
    assert "read successfully" in row["message"]
    assert not app.state.ctx.ledger.transactions()
    svc.run("manual", wait=True)
    assert svc.import_history(slug)[0] == row
    svc.retry_import(row["id"])
    assert svc.import_history(slug)[0] == row
    svc.commit_import(slug, stage(svc, slug, 4))
    rows = settled(svc, slug)
    assert rows[1] == row
    assert ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD") == Decimal(10)


def test_repaired_failed_source_has_distinct_status_and_snapshot_is_cleaned(service, monkeypatch):
    from tally_connectors.base import ConnectorError
    from tally_connectors.filedrop.connector import FiledropConnector

    app, svc, slug = service
    token = stage(svc, slug, 1)
    fetch = FiledropConnector.fetch
    paths = []

    def fail(connector, *args, **kwargs):
        paths.append(connector.dir)
        raise ConnectorError("synthetic read failure")

    monkeypatch.setattr(FiledropConnector, "fetch", fail)
    svc.commit_import(slug, token)
    assert settled(svc, slug)[0]["status"] == "failed"
    assert not paths[0].exists()
    monkeypatch.setattr(FiledropConnector, "fetch", fetch)
    path = svc.inbox_dir("manual") / slug / token
    path.write_text(path.read_text().replace(",10,", ",999,"))
    svc.run("manual", wait=True)
    assert svc.import_history(slug)[0]["status"] == "source_changed"
    assert ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD") == Decimal(999)


def test_startup_in_another_process_leaves_a_finishing_run_alone(service, tmp_path):
    # Recovery trusts the connection lock, so a run must hold it until its final status is written (#228).
    child = """
import datetime as dt, sys
from pathlib import Path
from tally_server.app import create_app
from tally_server.settings import Settings

root = Path(sys.argv[1])
create_app(
    Settings(
        token="t",
        journal_dir=root / "journal",
        db_path=str(root / "db.sqlite"),
        secrets_dir=root / "secrets",
        inbox_dir=root / "inbox",
        git_commit=False,
        scheduler="off",
        today=dt.date(2026, 12, 31),
    )
)
"""
    app, svc, slug = service
    svc.ctx.settings.sync_daily_budget = 0
    svc.commit_import(slug, stage(svc, slug, 1))
    svc.ctx.settings.sync_daily_budget = 20
    execute = svc.db.execute
    during = []

    def start_second_process(sql, params=()):
        if sql.startswith("UPDATE sync_runs SET status=?, finished_at=?"):
            subprocess.run([sys.executable, "-c", child, str(tmp_path)], check=True, timeout=30, capture_output=True)
            during.append(svc.db.one("SELECT status,error FROM sync_runs WHERE id=?", (params[-1],)))
        return execute(sql, params)

    svc.db.execute = start_second_process
    run = svc.run("manual")
    assert during == [{"status": "running", "error": None}]
    assert run["status"] == "done" and run["error"] is None
    assert not any("interrupted" in warning for warning in run["warnings"])
    assert ledger_balance(app.state.ctx.ledger, ACCOUNT, "USD") == Decimal("10.00")
