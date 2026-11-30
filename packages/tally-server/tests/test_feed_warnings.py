# ruff: noqa: F811
import datetime as dt
import json

import pytest
from fastapi.testclient import TestClient
from tally_connectors.base import ConnectorWarning, Snapshot
from tally_server.auth import Principal
from tally_server.db.connection import Database
from tally_server.errors import ApiError
from tally_server.operational_tools import OperationalTools
from tally_server.sync import warnings
from test_sync import _link_all, app, bridge, svc  # noqa: F401


def caveat(item="dep-1", account="ACT-ally-checking-1", date=None):
    return ConnectorWarning(
        code="missing_date",
        message="Settlement dates unavailable",
        item_id=item,
        external_account_id=account,
        date=date,
    )


LINKS = {"ACT-ally-checking-1": {"book_id": "default", "status": "mapped"}}


def test_group_members_review_changes_and_returning_warning():
    db = Database()

    def fetch(run, items, retain=True):
        return warnings.reconcile(db, "feed", run, items, LINKS, retain=retain)

    groups = fetch(1, [caveat(), caveat("dep-2", date=dt.date(2026, 1, 1))])
    g = groups[0]
    assert (g["count"], g["new_count"], g["undated_count"]) == (2, 2, 1)
    assert g["date_start"] == g["date_end"] == "2026-01-01"
    run = {"id": 1, "connector_id": "feed", "warning_groups": groups, "warnings": []}
    warnings.review(db, "feed", run, g["group_key"], g["fingerprint"], {"default"})
    reviewed = warnings.overlay(db, run)
    assert reviewed["warnings"] == [] and reviewed["warning_groups"][0]["reviewed"]
    g2 = fetch(2, [caveat(), caveat("dep-2", date=dt.date(2026, 1, 1)), caveat("dep-3")])[0]
    assert (g2["count"], g2["unreviewed_count"], g2["new_count"]) == (3, 1, 1)
    with pytest.raises(ApiError, match="Warnings changed"):
        warnings.review(db, "feed", run, g["group_key"], g["fingerprint"], None)
    # A preview that omits everything cannot retire members.
    assert fetch(3, [], retain=False) == []
    g4 = fetch(4, [caveat()])[0]
    assert g4["resolved_count"] == 2 and g4["reviewed"]
    assert fetch(5, [])[0]["resolved_count"] == 1
    returned = fetch(6, [caveat()])[0]
    assert returned["new_count"] == 1 and not returned["reviewed"]
    # An old identical snapshot cannot acknowledge a warning that disappeared and returned.
    stale = warnings.overlay(db, {**run, "warnings": [], "warning_groups": [g4]})
    assert not stale["warning_groups"][0]["reviewable"]


def test_grouping_scope_and_same_member_dedup():
    db = Database()
    groups = warnings.reconcile(
        db,
        "feed",
        1,
        [caveat(), caveat(), caveat(account="hidden")],
        {**LINKS, "hidden": {"book_id": "other", "status": "mapped"}},
        retain=True,
    )
    assert len(groups) == 2 and all(g["count"] == 1 for g in groups)
    run = {"warning_groups": groups}
    hidden = next(g for g in groups if g["book_id"] == "other")
    with pytest.raises(ApiError, match="permitted books"):
        warnings.review(db, "feed", run, hidden["group_key"], hidden["fingerprint"], {"default"})


def _install_warnings(svc, bridge, items):
    connector = bridge.connector()
    original = connector.fetch

    def fetch(*args, **kwargs):
        return original(*args, **kwargs).model_copy(update={"warnings": items})

    connector.fetch = fetch
    svc.factories["simplefin"] = lambda: connector


def test_real_sync_review_is_metadata_only_and_ui_retains_ids(app, svc, bridge):
    svc.run("simplefin")
    _link_all(app, svc)
    _install_warnings(svc, bridge, [caveat(f"dep-{i}") for i in range(50)])
    run = svc.run("simplefin")
    assert run["status"] == "done" and len(run["warnings"]) == 1
    g = run["warning_groups"][0]
    assert g["count"] == 50 and g["undated_count"] == 50
    directory = app.state.ctx.ledger.journal_dir
    before = {p: p.read_bytes() for p in directory.rglob("*.journal")}
    web = TestClient(app)
    web.cookies.set("tally_token", "t")
    response = web.get(f"/b/default/sync/runs/{run['id']}/status")
    assert response.status_code == 200
    assert "50 affected items" in response.text and "dep-49" in response.text
    assert "Dates unavailable for 50 items" in response.text
    assert f'action="/b/default/sync/runs/{run["id"]}/warnings/review"' in response.text
    result = web.post(
        f"/b/default/sync/runs/{run['id']}/warnings/review",
        data={"group_key": g["group_key"], "expected_fingerprint": g["fingerprint"]},
    )
    assert result.status_code == 200 and "reviewed" in result.text
    assert {p: p.read_bytes() for p in directory.rglob("*.journal")} == before
    again = svc.run("simplefin")
    assert not again["warnings"] and again["warning_groups"][0]["reviewed"]
    assert not svc.list_connectors()[0]["last_run"]["warnings"]
    assert not svc.list_runs(1)[0]["warnings"]
    assert "dep-49" in web.get("/b/default/connectors").text


def test_scoped_tool_hides_other_and_global_groups(app, svc, bridge):
    svc.run("simplefin")
    _link_all(app, svc)
    _install_warnings(svc, bridge, [caveat(), caveat("global", account=None), caveat("hidden", account="unknown")])
    run = svc.run("simplefin")
    actor = Principal("agent", "Scoped", "bearer-agent", book_scope=("default",))
    tools = OperationalTools(app.state.ctx, actor)
    shown = json.loads(tools.sync_run_status(run["id"]))
    assert len(shown["warning_groups"]) == 1 and "global" not in json.dumps(shown)
    hidden = next(g for g in run["warning_groups"] if g["book_id"] is None)
    assert tools.review_sync_warnings(run["id"], hidden["group_key"], hidden["fingerprint"]).startswith("ERROR")
    visible = shown["warning_groups"][0]
    updated = json.loads(tools.review_sync_warnings(run["id"], visible["group_key"], visible["fingerprint"]))
    assert updated["warning_groups"][0]["reviewed"]


def test_old_snapshot_and_legacy_warnings_remain_readable():
    snapshot = Snapshot.model_validate(
        {"connector_id": "feed", "fetched_at": "2026-01-01T00:00:00Z", "errors": ["auth required"]}
    )
    assert snapshot.warnings == [] and snapshot.errors == ["auth required"]


def test_warning_copy_change_keeps_reviewed_members():
    db = Database()
    groups = warnings.reconcile(db, "feed", 1, [caveat()], LINKS, retain=True)
    g = groups[0]
    warnings.review(db, "feed", {"warning_groups": groups}, g["group_key"], g["fingerprint"], None)
    changed = caveat().model_copy(update={"message": "Clearer explanation of the same missing date"})
    next_group = warnings.reconcile(db, "feed", 2, [changed], LINKS, retain=True)[0]
    assert next_group["reviewed"] and next_group["new_count"] == next_group["resolved_count"] == 0
    assert next_group["message"] == changed.message


def test_removing_feed_clears_reviews_but_keeps_historical_warning_rows(app, svc, bridge):
    svc.run("simplefin")
    _link_all(app, svc)
    _install_warnings(svc, bridge, [caveat()])
    run = svc.run("simplefin")
    group = run["warning_groups"][0]
    svc.review_warnings(run["id"], group["group_key"], group["fingerprint"])
    svc.remove("simplefin")
    assert svc.db.query("SELECT * FROM feed_warning_reviews WHERE connector_id='simplefin'") == []
    assert svc.get_run(run["id"])["warning_groups"][0]["count"] == 1
    svc.register(
        "simplefin", display_name="Reconnected", connector_id="simplefin", secret="https://u:p@bridge.test/simplefin"
    )
    _install_warnings(svc, bridge, [caveat()])
    svc.run("simplefin")
    group = svc.run("simplefin")["warning_groups"][0]
    assert not group["reviewed"] and group["resolved_count"] == 0
