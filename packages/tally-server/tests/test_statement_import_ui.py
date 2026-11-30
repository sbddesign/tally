"""Account-centered imports: results, recovery, book isolation and advanced file sources."""

import threading

from fastapi.testclient import TestClient
from tally_connectors.base import ConnectorError
from tally_connectors.filedrop.connector import FiledropConnector
from test_statement_imports import ACCOUNT, settled, stage
from test_statement_imports import service as service


def browser(app):
    return TestClient(app, headers={"Authorization": "Bearer t"})


def test_account_history_four_statements_and_shared_result_labels(service):
    app, svc, slug = service
    client = browser(app)
    path = f"/b/default/accounts/{ACCOUNT}"
    assert "No statements imported yet" in client.get(path).text
    for quarter in (1, 4, 7, 10):
        token = stage(svc, slug, quarter)
        response = client.post(path + f"/import/{token}/run", follow_redirects=False)
        assert response.status_code == 303 and response.headers["location"] == path + "#account-imports"
        settled(svc, slug)
    rows = svc.import_history(slug)
    page = client.get(path).text
    assert "Statement history · 4" in page and page.count("Import details") == 4
    assert 'hx-trigger="every 2s"' not in page
    assert all(row["file_name"] in page for row in rows)
    assert "Import statement" in page and "Source retained" in page
    detail = client.get(path + f"/imports/{rows[0]['id']}")
    assert detail.status_code == 200 and "Shared refresh" in detail.text
    assert "counts and warnings may include other files" in detail.text
    # Retrying the accepted HTTP token is safe and keeps one history event.
    client.post(path + f"/import/{token}/run")
    assert len(svc.import_history(slug)) == 4
    duplicate = stage(svc, slug, 10)
    client.post(path + f"/import/{duplicate}/run")
    latest = settled(svc, slug)[0]
    detail = client.get(path + f"/imports/{latest['id']}")
    assert "cross-file matches imported once" in detail.text
    assert "separate identical purchases" in detail.text


def test_pending_retry_and_failure_stay_on_account_and_respect_identity(service, monkeypatch):
    app, svc, slug = service
    client = browser(app)
    path = f"/b/default/accounts/{ACCOUNT}"
    svc.ctx.settings.sync_daily_budget = 0
    token = stage(svc, slug, 1)
    client.post(path + f"/import/{token}/run")
    entry = svc.import_history(slug)[0]
    page = client.get(path).text
    assert "awaiting processing" in page and "Retry import" in page
    assert 'hx-trigger="every 2s"' not in page
    svc.add_manual_account(name="Other", ledger_account="assets:other")
    assert client.get(f"/b/default/accounts/assets:other/imports/{entry['id']}").status_code == 404
    wrong = client.post(f"/b/default/accounts/assets:other/imports/{entry['id']}/retry")
    assert "no such import" in wrong.text
    other = svc.ctx.books.create("Other book")
    assert client.get(f"/b/{other['id']}/accounts/{ACCOUNT}/imports/{entry['id']}").status_code == 404
    svc.ctx.settings.sync_daily_budget = 20
    original = FiledropConnector.fetch

    def fail(*args, **kwargs):
        raise ConnectorError("synthetic statement failure")

    monkeypatch.setattr(FiledropConnector, "fetch", fail)
    client.post(path + f"/imports/{entry['id']}/retry")
    assert settled(svc, slug)[0]["status"] == "failed"
    page = client.get(path).text
    assert "needs attention" in page and "synthetic statement failure" in page
    monkeypatch.setattr(FiledropConnector, "fetch", original)
    client.post(path + f"/imports/{entry['id']}/retry")
    assert settled(svc, slug)[0]["status"] == "completed_with_warnings"
    assert "Failed" not in client.get(path).text


def test_processing_polls_then_refreshes_account_without_polling_forever(service, monkeypatch):
    app, svc, slug = service
    client = browser(app)
    path = f"/b/default/accounts/{ACCOUNT}"
    entered, release = threading.Event(), threading.Event()
    original = svc._stage

    def pause(*args):
        entered.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(svc, "_stage", pause)
    try:
        token = stage(svc, slug, 1)
        response = client.post(path + f"/import/{token}/run", headers={"HX-Request": "true"})
        assert response.headers["HX-Redirect"].endswith("#account-imports")
        assert entered.wait(5)
        run_id = svc._active["manual"]
        assert f"/imports?watch={run_id}" in client.get(path).text
        assert "HX-Refresh" not in client.get(path + f"/imports?watch={run_id}").headers
    finally:
        release.set()
    settled(svc, slug)
    assert client.get(path + f"/imports?watch={run_id}").headers["HX-Refresh"] == "true"
    assert 'hx-trigger="every 2s"' not in client.get(path).text


def test_legacy_sources_and_advanced_filedrop_controls(service):
    app, svc, slug = service
    client = browser(app)
    (svc.inbox_dir("manual") / slug / "old.csv").write_text("date,amount,description\n")
    page = client.get(f"/b/default/accounts/{ACCOUNT}").text
    assert "original result unknown" in page and "Retained source" in page
    assert "Import details" not in page
    svc.register("filedrop", display_name="Custom folder", connector_id="custom", secret=None)
    feeds = client.get("/b/default/connectors").text
    assert 'id="connector-manual"' not in feeds
    assert 'id="connector-custom"' in feeds
    assert feeds.index("File sources · advanced") < feeds.index('id="connector-custom"')
    assert "upload a statement, open its account" in feeds


def test_refresh_refusal_is_visible_without_pending_uploads(service):
    app, svc, _ = service
    client = browser(app)
    path = f"/b/default/accounts/{ACCOUNT}"
    svc.ctx.settings.sync_daily_budget = 0
    response = client.post(path + "/refresh-statements")
    assert "No new refresh started" in response.text
    assert "0 refresh requests left today" in response.text
    assert 'disabled title="Today’s refresh budget is used up"' in response.text
    assert not svc.list_runs(10)
    svc.ctx.settings.sync_daily_budget = 20
    # Simulate a different process: no local _active entry, but the feed lock is held.
    with svc.connection_lock("manual"):
        response = client.post(path + "/refresh-statements", headers={"HX-Request": "true"})
    assert response.headers["HX-Redirect"] == path + "?statement_refresh=unavailable#account-imports"
    assert "No new refresh started" in client.get(response.headers["HX-Redirect"]).text
    assert not svc.list_runs(10)


def test_source_changed_and_empty_outcomes_do_not_offer_retry(service):
    from test_statement_imports import RULES

    app, svc, slug = service
    client = browser(app)
    path = f"/b/default/accounts/{ACCOUNT}"
    name = svc.stage_upload(slug, "quiet.csv", b"date,amount,description,id\n")
    svc.preview_import(slug, name, RULES)
    svc.commit_import(slug, name)
    settled(svc, slug)
    assert "No transactions" in client.get(path).text
    svc.ctx.settings.sync_daily_budget = 0
    token = stage(svc, slug, 1)
    svc.commit_import(slug, token)
    source = svc.inbox_dir("manual") / slug / token
    source.write_text(source.read_text().replace(",10,", ",999,"))
    svc.ctx.settings.sync_daily_budget = 20
    svc.run("manual", wait=True)
    page = client.get(path).text
    assert "Source changed" in page and "Accepted source files have changed" in page
    assert "Retry import" not in page
    entry = svc.import_history(slug)[0]
    detail = client.get(path + f"/imports/{entry['id']}").text
    assert "result cannot be verified" in detail and "Retry import" not in detail
