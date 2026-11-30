"""Web UI: cookie login, pages, htmx partials, Refresh polling and the mapping form."""

import datetime as dt
import json
import shutil
import time
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from tally_connectors.base import ChainTip, ExternalAccount, Snapshot
from tally_connectors.simplefin.client import SimpleFinClient
from tally_connectors.simplefin.connector import SimpleFinConnector
from tally_core.fixtures import SAMPLE_JOURNAL
from tally_server.app import create_app
from tally_server.settings import Settings

ROOT = Path(__file__).resolve().parents[2]
JOURNAL_FIXTURE = SAMPLE_JOURNAL
SIMPLEFIN_FIXTURE = ROOT / "tally-connectors" / "tests" / "fixtures" / "simplefin_accounts.json"
TOKEN = "ui-token"
TODAY = dt.date(2026, 8, 24)


class FakeBridge:
    """Serves a copy of the SimpleFIN fixture through an httpx mock transport."""

    def __init__(self):
        self.data = json.loads(SIMPLEFIN_FIXTURE.read_text())

    def handler(self, req: httpx.Request):
        return httpx.Response(200, json=self.data)

    def connector(self):
        client = SimpleFinClient(
            "https://u:p@bridge.test/simplefin", http=httpx.Client(transport=httpx.MockTransport(self.handler))
        )
        return SimpleFinConnector("simplefin", "unused", client=client)


def _make_app(tmp_path, *, single_file: bool):
    jd = tmp_path / "journal"
    jd.mkdir()
    if single_file:
        shutil.copyfile(JOURNAL_FIXTURE, jd / "main.journal")
    s = Settings(
        token=TOKEN,
        journal_dir=jd,
        git_commit=False,
        db_path=":memory:",
        secrets_dir=tmp_path / "secrets",
        inbox_dir=tmp_path / "inbox",
        dist_dir=tmp_path / "dist",
        scheduler="off",
        today=TODAY,
    )
    app = create_app(s)
    svc = app.state.ctx.sync
    svc.register(
        "simplefin", display_name="SimpleFIN", connector_id="simplefin", secret="https://u:p@bridge.test/simplefin"
    )
    svc.factories["simplefin"] = FakeBridge().connector
    return app


@pytest.fixture
def app(tmp_path):
    """Single-file layout with the sample journal (no accounts.journal is included -> no declared accounts)."""
    return _make_app(tmp_path, single_file=True)


@pytest.fixture
def empty_app(tmp_path):
    """Multi-file layout created by layout.init_journal_dir with no transactions at all."""
    return _make_app(tmp_path, single_file=False)


@pytest.fixture
def client(app):
    c = TestClient(app)
    c.cookies.set("tally_token", TOKEN)
    return c


@pytest.fixture
def anon(app):
    return TestClient(app)


# ------------------------------------------------------------------- auth
def test_unauthenticated_redirects_to_login(anon):
    r = anon.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    r = anon.get("/b/default/connectors", follow_redirects=False)
    assert r.status_code == 303
    # htmx fragments get a client-side redirect instead of the login page swapped into a fragment
    r = anon.get("/b/default/sync", headers={"HX-Request": "true"}, follow_redirects=False)
    assert r.status_code == 401 and r.headers["HX-Redirect"] == "/login"


def test_login_form_and_bad_token(anon):
    r = anon.get("/login")
    assert r.status_code == 200 and 'type="password"' in r.text and 'name="token"' in r.text
    r = anon.post("/login", data={"token": "nope"}, follow_redirects=False)
    assert r.status_code == 200 and "not correct" in r.text and "tally_token" not in r.headers.get("set-cookie", "")


def test_login_sets_cookie_and_logout_clears_it(anon):
    r = anon.post("/login", data={"token": TOKEN}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"tally_token={TOKEN}") and "HttpOnly" in cookie and "Path=/" in cookie
    assert "Max-Age=31536000" in cookie and "SameSite=lax" in cookie.lower().replace("samesite", "SameSite")
    assert anon.get("/b/default/", follow_redirects=False).status_code == 200  # TestClient kept the cookie jar
    r = anon.post("/logout", follow_redirects=False)
    assert (
        r.status_code == 303 and "Max-Age=0" in r.headers["set-cookie"] or 'tally_token=""' in r.headers["set-cookie"]
    )
    assert anon.get("/", follow_redirects=False).status_code == 303


def test_bearer_header_also_works(app):
    r = TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"}).get("/b/default/", follow_redirects=False)
    assert r.status_code == 200


# ------------------------------------------------------------------ pages
def test_activity_home(client):
    r = client.get("/b/default/")
    assert r.status_code == 200
    # the household's question first: a period strip and a plain-English feed
    assert "August 2026" in r.text and ">In<" in r.text and ">Out<" in r.text and ">Net<" in r.text
    assert "Paycheck" in r.text and "Salary" in r.text  # income:salary shown as a display name
    assert 'hx-get="/b/default/txn/' in r.text and 'hx-target="#sheet-body"' in r.text
    assert 'href="/b/default/categories?period=this%20month"' in r.text
    assert "Needs attention" not in r.text or "to categorize" in r.text
    assert "/static/htmx.min.js" in r.text and "/static/tally.css" in r.text and "/static/tally.js" in r.text
    # hledger paths never lead: the feed shows display names, the sheet carries the paths
    main = r.text.split("<main")[1].split("</main>")[0]
    assert "assets:bank:checking" not in main and "Checking" in main


def test_activity_period_partial_and_bad_period(client):
    r = client.get("/b/default/activity", params={"period": "last month"})
    assert r.status_code == 200 and 'id="period-view"' in r.text and "July 2026" in r.text and "<html" not in r.text
    r = client.get("/b/default/activity", params={"period": "not a period!!"})
    assert r.status_code == 200 and 'class="error"' in r.text
    r = client.get("/b/default/", params={"period": "not a period!!"})
    assert r.status_code == 200 and "Showing this month instead" in r.text


def test_categories_balances_books(client):
    r = client.get("/b/default/categories", params={"period": "this year"})
    assert (
        r.status_code == 200
        and "Groceries" in r.text
        and 'href="/b/default/accounts/expenses:groceries?period=this%20year"' in r.text
    )
    assert "Spending" in r.text and "Income" in r.text and 'class="bar-fill"' in r.text
    r = client.get("/b/default/categories/view", params={"period": "last month"})
    assert r.status_code == 200 and 'id="categories-view"' in r.text and "<html" not in r.text
    r = client.get("/b/default/balances")
    assert r.status_code == 200 and "Net worth" in r.text and "Assets" in r.text and "Debts" in r.text
    assert 'href="/b/default/accounts/assets:bank:checking"' in r.text and "Checking" in r.text and "BTC" in r.text
    # the Assets and Debts headings open their roots, like every other name on the page (#22)
    assert (
        'href="/b/default/accounts/assets">Assets</a>' in r.text
        and 'href="/b/default/accounts/liabilities">Debts</a>' in r.text
    )
    r = client.get("/b/default/books")
    assert r.status_code == 200 and "main.journal" in r.text and "2026-08-24" in r.text and "hledger" in r.text


def test_transaction_sheet(client, app):
    t = next(x for x in app.state.ctx.ledger.transactions("") if x.description == "Kroger")
    r = client.get(f"/b/default/txn/{t.index}", headers={"HX-Request": "true"})
    assert r.status_code == 200 and "<html" not in r.text and "Kroger" in r.text
    assert "expenses:groceries" in r.text and "In the books" in r.text and 'class="posting"' in r.text
    r = client.get(f"/b/default/txn/{t.index}")
    assert r.status_code == 200 and "<html" in r.text
    assert client.get("/b/default/txn/999999").status_code == 404


def test_htmx_request_gets_partial_without_chrome(client):
    r = client.get("/b/default/", headers={"HX-Request": "true"})
    assert r.status_code == 200 and ">Net<" in r.text and "<html" not in r.text


def test_account_page_and_period_partial(client):
    r = client.get("/b/default/accounts/assets:bank:checking")
    assert r.status_code == 200 and "assets:bank:checking" in r.text and ">Checking<" in r.text
    assert 'hx-get="/b/default/accounts/assets:bank:checking/transactions"' in r.text and "Last month" in r.text
    r = client.get("/b/default/accounts/assets:bank:checking/transactions", params={"period": "last month"})
    assert r.status_code == 200 and 'id="txns"' in r.text
    assert "Jul 15</h3>" in r.text and "Aug 1</h3>" not in r.text  # July only (today is 2026-08-24)
    assert "<html" not in r.text
    r = client.get("/b/default/accounts/assets:bank:checking/transactions", params={"period": "this month"})
    assert "Aug 15</h3>" in r.text and "Jul 15</h3>" not in r.text
    r = client.get("/b/default/accounts/assets:bank:checking/transactions", params={"period": "not a period!!"})
    assert r.status_code == 200 and 'class="error"' in r.text
    assert "No transactions" in client.get("/b/default/accounts/does:not:exist").text


def test_static_assets(client):
    assert client.get("/static/htmx.min.js").status_code == 200
    assert "prefers-color-scheme" in client.get("/static/tally.css").text
    assert client.get("/static/tally.js").status_code == 200
    assert client.get("/static/fonts/figtree.woff2").status_code == 200


def test_favicon_set(anon):
    """The icons are public (browsers fetch them before anyone logs in) and every size the head links to exists."""
    login = anon.get("/login").text
    assert '<link rel="icon" href="/favicon.ico" sizes="32x32">' in login
    assert 'href="/static/favicon.svg?v=' in login and 'type="image/svg+xml"' in login
    assert 'rel="apple-touch-icon" href="/static/apple-touch-icon.png?v=' in login
    assert 'rel="manifest" href="/static/site.webmanifest?v=' in login
    ico = anon.get("/favicon.ico")
    assert ico.status_code == 200 and ico.headers["content-type"] == "image/x-icon" and ico.content[:4] == b"\0\0\1\0"
    svg = anon.get("/static/favicon.svg")
    assert svg.status_code == 200 and "#157a5b" in svg.text and svg.text.count("v14") == 4  # four bars on the green
    manifest = anon.get("/static/site.webmanifest").json()
    assert manifest["name"] == "tally"
    for icon in manifest["icons"]:
        assert anon.get(icon["src"]).headers["content-type"] == "image/png"
    assert anon.get("/static/apple-touch-icon.png").status_code == 200


def test_install_guide_is_public_and_links_stay_global(client, anon, app):
    for c in (anon, client):
        page = c.get("/install", follow_redirects=False)
        assert page.status_code == 200
        assert "Open as Web App" in page.text and "Add to Home Screen" in page.text
        assert "private-network connection" in page.text
        assert "data-install-button hidden" in page.text  # only offer the native action when the browser can do it
    for path in ("/b/default/", "/b/default/settings", "/login"):
        page = (anon if path == "/login" else client).get(path)
        assert 'href="/install"' in page.text
    # The public guide and worker must not become a book picker for a multi-book household.
    app.state.ctx.books.create("Second book")
    assert "Open as Web App" in client.get("/install").text
    worker = client.get("/service-worker.js", follow_redirects=False)
    assert worker.status_code == 200 and "javascript" in worker.headers["content-type"]


def test_home_screen_launch_retains_normal_auth(anon):
    manifest = anon.get("/static/site.webmanifest").json()
    assert manifest["id"] == "/" and manifest["scope"] == "/"
    assert manifest["display"] == "standalone"
    assert anon.get(manifest["start_url"], follow_redirects=False).headers["location"] == "/login"
    anon.post("/login", data={"token": TOKEN})
    assert "Activity" in anon.get(manifest["start_url"]).text
    anon.post("/logout")
    assert anon.get(manifest["start_url"], follow_redirects=False).headers["location"] == "/login"


def test_offline_assets_are_public_and_worker_is_revalidated(anon):
    worker = anon.get("/service-worker.js", follow_redirects=False)
    assert worker.status_code == 200 and "javascript" in worker.headers["content-type"]
    assert worker.headers["cache-control"] == "no-cache"
    offline = anon.get("/static/offline.html")
    assert offline.status_code == 200 and "Try again" in offline.text
    assert "Paycheck" not in offline.text and TOKEN not in offline.text
    assert anon.get("/static/install.js").status_code == 200
    assert anon.get("/static/copy.js").status_code == 200


def test_every_page_loads_the_copy_buttons(client):
    """Invite links, tokens and agent credentials are shown once; their Copy buttons need copy.js (#159)."""
    page = client.get("/settings").text
    assert '<script src="/static/copy.js?v=' in page and "data-copy" not in client.get("/static/tally.js").text


# ------------------------------------------------------------ connectors
def _poll_until_done(client, run_id: int) -> str:
    for _ in range(50):
        r = client.get(f"/b/default/sync/runs/{run_id}/status")
        assert r.status_code == 200
        if "hx-trigger" not in r.text:
            return r.text
        time.sleep(0.1)
    raise AssertionError("run never finished")


@pytest.fixture
def sync_client(empty_app):
    """Multi-file layout: the realistic case, where declared-account validation is enforced."""
    c = TestClient(empty_app)
    c.cookies.set("tally_token", TOKEN)
    return c


def test_connectors_refresh_and_mapping(sync_client, empty_app):
    client, app = sync_client, empty_app
    r = client.get("/b/default/connectors")
    assert r.status_code == 200 and "SimpleFIN" in r.text and 'hx-post="/b/default/connectors/simplefin/sync"' in r.text
    assert 'id="accounts-simplefin"' in r.text and "No external accounts discovered" in r.text

    r = client.post("/b/default/connectors/simplefin/sync")
    assert r.status_code == 200 and 'class="run-status' in r.text
    run_id = app.state.ctx.sync.list_runs(1)[0]["id"]
    html = _poll_until_done(client, run_id)
    assert "done" in html and 'hx-swap-oob="true"' in html and 'id="accounts-simplefin"' in html
    assert "Ally Bank" in html and "ACT-ally-checking-1" in html and "unmapped" in html

    # the page now lists the discovered accounts with the mapping form
    r = client.get("/b/default/connectors")
    assert "Interest Checking" in r.text and 'name="new_account"' in r.text and "$1,234.56" in r.text

    r = client.post(
        "/b/default/connectors/simplefin/accounts/ACT-ally-checking-1/link",
        data={"new_account": "assets:bank:ally-checking", "assert_balance": "on", "action": "map"},
    )
    assert r.status_code == 200 and "mapped" in r.text and "assets:bank:ally-checking" in r.text
    assert r.text.lstrip().startswith("<tbody")
    link = next(x for x in app.state.ctx.sync.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["status"] == "mapped" and link["assert_balance"] is True
    assert "account assets:bank:ally-checking" in (app.state.ctx.ledger.journal_dir / "accounts.journal").read_text()

    r = client.post("/b/default/connectors/simplefin/accounts/ACT-amex-blue-9/link", data={"action": "ignore"})
    assert r.status_code == 200 and "badge-ignored" in r.text
    r = client.post("/b/default/connectors/simplefin/accounts/ACT-amex-blue-9/link", data={"action": "unmap"})
    assert "badge-unmapped" in r.text

    # errors render inline in the row with HTTP 200
    r = client.post("/b/default/connectors/simplefin/accounts/ACT-brokerage-roth-3/link", data={"action": "map"})
    assert r.status_code == 200 and "ledger_account is required" in r.text and r.text.lstrip().startswith("<tbody")
    r = client.post(
        "/b/default/connectors/simplefin/accounts/nope/link", data={"action": "map", "new_account": "assets:x"}
    )
    assert r.status_code == 200 and "unknown external account" in r.text
    r = client.post(
        "/b/default/connectors/simplefin/accounts/ACT-brokerage-roth-3/link",
        data={"action": "map", "ledger_account": "assets:typo"},
    )
    assert "not a declared account" in r.text and "badge-unmapped" in r.text

    # a second sync imports the mapped account's history
    r = client.post("/b/default/connectors/simplefin/sync")
    run_id = app.state.ctx.sync.list_runs(1)[0]["id"]
    html = _poll_until_done(client, run_id)
    assert "done" in html and "assets:bank:ally-checking" in html and "reconciled" in html

    r = client.get("/b/default/sync")
    assert r.status_code == 200 and "simplefin" in r.text and html.count("done") >= 1 and "balances only" in r.text
    assert client.get("/b/default/sync/runs/999999/status").status_code == 404


def test_mapped_feed_account_freshness_and_regression(sync_client, empty_app):
    """A successful refresh can still contain old data; an older date is a stronger warning."""
    client, app = sync_client, empty_app
    svc = app.state.ctx.sync
    bridge = svc.factories["simplefin"].__self__

    def refresh():
        assert client.post("/b/default/connectors/simplefin/sync").status_code == 200
        run_id = svc.list_runs(1)[0]["id"]
        assert "done" in _poll_until_done(client, run_id)
        return run_id

    refresh()  # discover, then map only one of the three external accounts
    response = client.post(
        "/b/default/connectors/simplefin/accounts/ACT-ally-checking-1/link",
        data={"new_account": "assets:bank:ally-checking", "assert_balance": "on", "action": "map"},
    )
    assert response.status_code == 200
    fresh_run = refresh()
    link = next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["freshness"] == "fresh" and link["max_balance_date"] == "2026-08-24"
    assert "Data as of" not in client.get("/b/default/connectors").text
    assert "stale feed data" not in client.get("/b/default/").text

    # Time alone makes the account stale, without changing a healthy sync status.
    app.state.ctx.ledger.today = TODAY + dt.timedelta(days=9)
    link = next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["freshness"] == "stale"
    stale_page = client.get("/b/default/connectors").text
    assert "Data as of" in stale_page and "books match reported balance" in stale_page
    assert "Data as of" in client.get("/b/default/balances").text
    activity = client.get("/b/default/").text
    assert "1 account has stale feed data" in activity
    assert activity.count("has stale feed data") == 1
    # History and run detail retain the state seen when the run finished.
    assert "Account data" in client.get("/b/default/sync").text
    assert "Data as of" not in client.get(f"/b/default/sync/runs/{fresh_run}/status").text.split("<tbody", 1)[0]

    # A later refresh reporting an earlier balance date is never presented as merely stale.
    app.state.ctx.ledger.today = TODAY
    bridge.data["accounts"][0]["balance-date"] = int(
        dt.datetime.combine(TODAY - dt.timedelta(days=1), dt.time(), dt.UTC).timestamp()
    )
    regressed_run = refresh()
    link = next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["freshness"] == "regressed"
    assert link["last_balance_date"] == "2026-08-23" and link["max_balance_date"] == "2026-08-24"
    for path in (
        "/b/default/connectors",
        "/b/default/balances",
        "/b/default/sync",
        f"/b/default/sync/runs/{regressed_run}/status",
    ):
        assert "Date moved backward" in client.get(path).text
        assert "(was Aug 24)" in client.get(path).text
    assert "books match reported balance" in client.get("/b/default/connectors").text
    assert "reported an older balance date" in client.get("/b/default/").text
    assert svc.get_run(fresh_run)["accounts"]["accounts"][0]["freshness"] == "fresh"


def test_missing_simplefin_balance_date_does_not_raise_high_water(sync_client, empty_app):
    client, app = sync_client, empty_app
    svc = app.state.ctx.sync
    bridge = svc.factories["simplefin"].__self__
    bridge.data["accounts"][0].pop("balance-date")

    def refresh():
        assert client.post("/b/default/connectors/simplefin/sync").status_code == 200
        assert "done" in _poll_until_done(client, svc.list_runs(1)[0]["id"])

    refresh()
    response = client.post(
        "/b/default/connectors/simplefin/accounts/ACT-ally-checking-1/link",
        data={"new_account": "assets:bank:ally-checking", "assert_balance": "on", "action": "map"},
    )
    assert response.status_code == 200
    refresh()
    link = next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["max_balance_date"] is None
    assert link["last_balance_date_reported"] is False
    assert link["freshness"] == "no_source_date"
    for path in ("/b/default/connectors", "/b/default/balances", "/b/default/sync"):
        assert "No source date" in client.get(path).text
    activity = client.get("/b/default/").text
    assert "1 bank account has no source date" in activity
    assert activity.count("has no source date") == 1
    assert "Date not reported" in client.get("/b/default/connectors").text
    assert "balance not checked" in client.get(f"/b/default/sync/runs/{svc.list_runs(1)[0]['id']}/status").text

    bridge.data["accounts"][0]["balance-date"] = int(
        dt.datetime.combine(TODAY - dt.timedelta(days=3), dt.time(), dt.UTC).timestamp()
    )
    refresh()
    link = next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["last_balance_date"] == "2026-08-21"
    assert link["max_balance_date"] == "2026-08-21"
    assert link["freshness"] == "fresh"
    assert link["last_balance_date_reported"] is True
    assert "No source date" not in client.get("/b/default/connectors").text

    # A later fallback must not turn the last real report into a reassuring fresh date.
    bridge.data["accounts"][0].pop("balance-date")
    refresh()
    link = next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["max_balance_date"] == "2026-08-21"
    assert link["freshness"] == "no_source_date"
    assert "1 bank account has no source date" in client.get("/b/default/").text


def test_remapping_resets_balance_date_high_water(sync_client, empty_app):
    client, app = sync_client, empty_app
    svc = app.state.ctx.sync
    assert client.post("/b/default/connectors/simplefin/sync").status_code == 200
    assert "done" in _poll_until_done(client, svc.list_runs(1)[0]["id"])
    response = client.post(
        "/b/default/connectors/simplefin/accounts/ACT-ally-checking-1/link",
        data={"new_account": "assets:bank:ally-checking", "assert_balance": "on", "action": "map"},
    )
    assert response.status_code == 200
    svc.db.execute(
        "UPDATE account_state SET max_balance_date='2026-08-25' WHERE connector_id='simplefin' AND external_id='ACT-ally-checking-1'"
    )
    assert (
        next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")["freshness"] == "regressed"
    )
    svc.set_link("simplefin", "ACT-ally-checking-1", status="unmapped")
    svc.set_link("simplefin", "ACT-ally-checking-1", status="mapped")
    link = next(x for x in svc.links("simplefin") if x["external_id"] == "ACT-ally-checking-1")
    assert link["max_balance_date"] is None
    assert link["freshness"] == "fresh"


def test_mapping_on_single_file_journal_skips_declaration_check(client, app):
    client.post("/b/default/connectors/simplefin/sync")
    _poll_until_done(client, app.state.ctx.sync.list_runs(1)[0]["id"])
    assert app.state.ctx.ledger.account_names(declared_only=True) == []  # sample.journal declares nothing
    r = client.post(
        "/b/default/connectors/simplefin/accounts/ACT-ally-checking-1/link",
        data={"new_account": "assets:bank:ally-checking", "assert_balance": "on"},
    )
    assert r.status_code == 200 and "mapped" in r.text and "assets:bank:ally-checking" in r.text


def test_sync_errors_render_inline(client, app):
    app.state.ctx.settings.sync_daily_budget = 0
    r = client.post("/b/default/connectors/simplefin/sync")
    assert r.status_code == 200 and "budget" in r.text and 'class="error"' in r.text
    r = client.post("/b/default/connectors/nope/sync")
    assert r.status_code == 200 and "no connector" in r.text


def test_run_warnings_render_amber_not_red(sync_client, empty_app):
    """A done run with connector warnings uses amber; the red error box is for failures only."""
    client, app = sync_client, empty_app
    bridge = app.state.ctx.sync.factories["simplefin"].__self__
    bridge.data["errors"] = ["Connection to Ally Bank may need attention", "Connection to Ally Bank may need attention"]
    client.post("/b/default/connectors/simplefin/sync")
    run_id = app.state.ctx.sync.list_runs(1)[0]["id"]
    html = _poll_until_done(client, run_id)
    assert "badge-done" in html and 'class="warning"' in html and 'class="error"' not in html
    assert html.count("Connection to Ally Bank may need attention") == 1 and "Done with 1 warning" in html

    # history and the feed card expose every warning in a keyboard/touch-reachable disclosure, not a hover title
    for path in ("/b/default/sync", "/b/default/connectors"):
        r = client.get(path)
        assert (
            r.status_code == 200 and "tone-bad" not in r.text and 'title="' not in r.text.split("run-warnings")[-1][:80]
        )
        assert '<details class="run-warnings"><summary class="tone-warn">' in r.text and "1 warning" in r.text
        assert "<li>Connection to Ally Bank may need attention</li>" in r.text
    assert "badge-warn" in client.get("/b/default/connectors").text

    # a failure still renders red
    app.state.ctx.sync.db.execute(
        "UPDATE sync_runs SET status='failed', error='bridge unreachable', warnings=NULL WHERE id=?", (run_id,)
    )
    r = client.get(f"/b/default/sync/runs/{run_id}/status")
    assert 'class="error"' in r.text and "bridge unreachable" in r.text and 'class="warning"' not in r.text
    assert "tone-bad" in client.get("/b/default/sync").text

    # A failed run can retain warnings too; never describe that run as done.
    app.state.ctx.sync.db.execute(
        "UPDATE sync_runs SET warnings=? WHERE id=?",
        ('["One bank needs attention", "Another bank needs attention"]', run_id),
    )
    html = client.get(f"/b/default/sync/runs/{run_id}/status").text
    assert "2 warnings" in html and "Done with" not in html
    assert "bridge unreachable" in html and 'class="error"' in html
    for path in ("/b/default/sync", "/b/default/connectors"):
        html = client.get(path).text
        assert "2 warnings" in html and "caveat" not in html


def test_auth_required_run_offers_reauth_link(sync_client, empty_app):
    """Issue #10: an auth-required warning or failure links to the SimpleFIN Bridge account page; other errors don't."""
    client, app = sync_client, empty_app
    bridge = app.state.ctx.sync.factories["simplefin"].__self__
    link = 'href="https://beta-bridge.simplefin.org/my-account" target="_blank" rel="noopener noreferrer"'
    label = "Re-authenticate in SimpleFIN Bridge"

    bridge.data["errors"] = ["Auth required for account 'Ally Interest Checking'"]
    client.post("/b/default/connectors/simplefin/sync")
    run_id = app.state.ctx.sync.list_runs(1)[0]["id"]
    html = _poll_until_done(client, run_id)
    assert 'class="warning"' in html and link in html and label in html and 'class="reauth"' in html
    notice = "A bank login needs your attention"
    slot = 'id="reauth-simplefin" class="reauth-slot" hx-swap-oob="true"'
    assert slot in html and notice in html.split(slot)[1]  # the card notice is swapped in with the finished run
    feeds = client.get("/b/default/connectors").text
    assert feeds.count(link) == 2 and notice in feeds  # card notice + recent runs
    assert link in client.get("/b/default/sync").text

    # a failed run whose error says re-auth gets the link inside the red box
    app.state.ctx.sync.db.execute(
        "UPDATE sync_runs SET status='failed', error='Reauth required: Ally Bank', warnings=NULL WHERE id=?", (run_id,)
    )
    r = client.get(f"/b/default/sync/runs/{run_id}/status")
    assert 'class="error"' in r.text and link in r.text and label in r.text

    # other warnings and failures never show the button
    bridge.data["errors"] = ["Connection to Ally Bank may need attention"]
    client.post("/b/default/connectors/simplefin/sync")
    run_id = app.state.ctx.sync.list_runs(1)[0]["id"]
    html = _poll_until_done(client, run_id)
    assert 'class="warning"' in html and link not in html and label not in html
    # ...and the re-authenticate-then-refresh flow clears the card notice without a page reload:
    # the finished run swaps in an empty slot out-of-band
    assert slot in html and notice not in html
    app.state.ctx.sync.db.execute(
        "UPDATE sync_runs SET status='failed', error='bridge unreachable', warnings=NULL WHERE id=?", (run_id,)
    )
    assert link not in client.get(f"/b/default/sync/runs/{run_id}/status").text
    # the card notice follows the latest run; only the earlier auth-required run in the history keeps its link
    feeds = client.get("/b/default/connectors").text
    assert "A bank login needs your attention" not in feeds and feeds.count(link) == 1
    assert client.get("/b/default/sync").text.count(link) == 1


class FakeWallet:
    """A Bitcoin feed whose node answers every refresh; the tip is what changes."""

    kind = "bitcoin"
    connector_id = "cold"

    def __init__(self):
        self.tip = None

    def __call__(self):
        return self

    def fetch(self, window=None, *, balances_only=False):
        noon = dt.datetime.combine(TODAY, dt.time(12), dt.UTC)
        return Snapshot(
            connector_id="cold",
            fetched_at=noon,
            accounts=[
                ExternalAccount(
                    id="wallet",
                    institution="Bitcoin",
                    name="Cold storage",
                    currency="BTC",
                    balance=Decimal("0"),
                    balance_date=TODAY,
                    chain_tip=ChainTip(checked_at=noon, **self.tip),
                )
            ],
        )


def _hours_before_noon(hours):
    return dt.datetime.combine(TODAY, dt.time(12), dt.UTC) - dt.timedelta(hours=hours)


def test_a_refreshed_node_behind_the_chain_is_not_shown_as_healthy(sync_client, empty_app):
    client, app = sync_client, empty_app
    svc = app.state.ctx.sync
    wallet = FakeWallet()
    svc.register("bitcoin", display_name="Cold", connector_id="cold", secret="t:t", config={"wallet": "tally-cold"})
    svc.factories["cold"] = wallet

    def refresh(**tip):
        wallet.tip = {"chain": "main", "height": 900_000, "headers": 900_000, **tip}
        assert client.post("/b/default/connectors/cold/sync").status_code == 200
        run_id = svc.list_runs(1)[0]["id"]
        html = _poll_until_done(client, run_id)
        assert "done" in html
        return html, next(x for x in svc.links("cold") if x["external_id"] == "wallet")

    refresh(block_time=_hours_before_noon(0.2))
    response = client.post(
        "/b/default/connectors/cold/accounts/wallet/link",
        data={"new_account": "assets:bitcoin:cold-storage", "assert_balance": "on", "action": "map"},
    )
    assert response.status_code == 200

    # Healthy: the tip is reported with the refresh and nothing warns.
    html, link = refresh(block_time=_hours_before_noon(0.2))
    assert link["chain_lag"]["state"] == "current" and link["freshness"] == "fresh"
    assert "Node at block 900,000, newest block 12 minutes old." in html and "reconciled" in html
    assert "Node behind" not in html
    for path in ("/b/default/connectors", "/b/default/balances", "/b/default/", "/b/default/sync"):
        assert "Node behind" not in client.get(path).text
    assert "may miss recent transactions" not in client.get("/b/default/").text
    assert "Chain tip not checked" not in svc.refresh_by_account("cold-storage")

    # Recently refreshed, wallet matches, node stuck: the feed-age check stays quiet and this one speaks.
    html, link = refresh(block_time=_hours_before_noon(5))
    assert link["chain_lag"]["state"] == "behind" and link["freshness"] == "fresh"
    assert "Node behind · 5 hours" in html
    assert "books match reported balance" in html and ">reconciled<" not in html
    feeds = client.get("/b/default/connectors").text
    assert "Node behind · 5 hours" in feeds and "Check that Bitcoin Core has peers" in feeds
    assert "books match reported balance" in feeds and ">reconciled<" not in feeds
    assert "Data as of" not in feeds
    assert "Node behind" in client.get("/b/default/balances").text
    assert "Node behind" in client.get("/b/default/sync").text
    activity = client.get("/b/default/").text
    assert "1 wallet may miss recent transactions" in activity
    assert "the node&#39;s newest block was 5 hours old" in activity and "stale feed data" not in activity

    # The same state reaches a tool or API caller through the refresh report.
    report = svc.refresh_by_account("cold-storage")
    assert "NODE BEHIND: the node's newest block was 5 hours old" in report
    assert "Chain tip not checked" not in report

    # A node whose peers are ahead is behind however new its tip looks.
    html, link = refresh(block_time=_hours_before_noon(0.2), headers=900_008)
    assert link["chain_lag"]["state"] == "behind" and "Node behind · 8 blocks" in html
    assert "the node was 8 blocks behind its peers" in client.get("/b/default/").text

    # A tip time the node would not give is neither healthy nor an accusation, and costs no refresh.
    html, link = refresh(block_time=None)
    assert link["chain_lag"]["state"] == "unknown" and "Chain tip not checked" in html
    assert "books match reported balance" in html and ">reconciled<" not in html
    assert "may miss recent transactions" not in client.get("/b/default/").text
    report = svc.refresh_by_account("cold-storage")
    assert "Chain tip not checked: the node did not report its newest block's time" in report
    assert "NODE BEHIND" not in report

    # Time passing without a refresh is the feed-age check's finding, not a lagging node.
    html, link = refresh(block_time=_hours_before_noon(0.2))
    app.state.ctx.ledger.today = TODAY + dt.timedelta(days=9)
    link = next(x for x in svc.links("cold") if x["external_id"] == "wallet")
    assert link["freshness"] == "stale" and link["chain_lag"]["state"] == "current"
    activity = client.get("/b/default/").text
    assert "stale feed data" in activity and "may miss recent transactions" not in activity
