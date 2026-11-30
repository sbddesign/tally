"""Connecting, re-keying and removing feeds from the browser and the API, without ever reaching the network."""

import base64
import datetime as dt
import json
import threading
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from tally_connectors.simplefin.client import SimpleFinClient
from tally_connectors.simplefin.connector import SimpleFinConnector
from tally_connectors.strike.client import StrikeClient
from tally_connectors.strike.connector import StrikeConnector
from tally_server.accounts import add_accounts
from tally_server.app import create_app
from tally_server.errors import ApiError
from tally_server.settings import Settings
from tally_server.sync.service import MANUAL_ID

FIXTURES = Path(__file__).resolve().parents[2] / "tally-connectors" / "tests" / "fixtures"
TOKEN = "t"
TODAY = dt.date(2026, 8, 24)
ACCESS_URL = "https://u:p@bridge.test/simplefin"
SETUP_TOKEN = base64.b64encode(b"https://bridge.test/claim/abc").decode()
LEDGER = "assets:bank:ally-checking"


class FakeBridge:
    """Answers the claim POST with the access URL and every GET with the accounts fixture."""

    def __init__(self):
        self.data = json.loads((FIXTURES / "simplefin_accounts.json").read_text())
        self.claims = 0
        self.calls: list[str] = []

    def handler(self, req: httpx.Request):
        if req.method == "POST":
            self.claims += 1
            return httpx.Response(200, text=ACCESS_URL)
        self.calls.append(req.url.path)
        return httpx.Response(200, json=self.data)

    def http(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self.handler))

    def connector(self, connector_id: str = "simplefin"):
        return SimpleFinConnector(connector_id, "unused", client=SimpleFinClient(ACCESS_URL, http=self.http()))


def strike_http(good_key: str = "sk-good") -> httpx.Client:
    def handler(req: httpx.Request):
        if req.headers.get("authorization") != f"Bearer {good_key}":
            return httpx.Response(401, text="unauthorized")
        return httpx.Response(200, json=json.loads((FIXTURES / "strike_balances.json").read_text()))

    return httpx.Client(transport=httpx.MockTransport(handler))


@pytest.fixture
def bridge():
    return FakeBridge()


@pytest.fixture
def app(tmp_path):
    s = Settings(
        token=TOKEN,
        journal_dir=tmp_path / "journal",
        git_commit=False,
        db_path=":memory:",
        secrets_dir=tmp_path / "secrets",
        inbox_dir=tmp_path / "inbox",
        dist_dir=tmp_path / "dist",
        scheduler="off",
        today=TODAY,
    )
    return create_app(s)


@pytest.fixture
def svc(app):
    return app.state.ctx.sync


@pytest.fixture
def api(app):
    return TestClient(app, headers={"Authorization": f"Bearer {TOKEN}"})


def _wait(svc, run_id: int) -> dict:
    for _ in range(50):
        run = svc.get_run(run_id)
        if run["status"] not in ("queued", "running"):
            return run
        time.sleep(0.1)
    raise AssertionError("run never finished")


def _ids(svc) -> set[str]:
    return {c["id"] for c in svc.list_connectors()}


# ------------------------------------------------------------------ service
def test_connect_simplefin_stores_the_access_url_and_discovers_accounts(app, svc, bridge, tmp_path):
    svc.factories["simplefin"] = bridge.connector  # the discovery thread must never reach the network
    conn, run = svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
    assert bridge.claims == 1
    assert conn["id"] == "simplefin" and conn["kind"] == "simplefin" and conn["name"] == "SimpleFIN Bridge"
    assert conn["has_secret"] and conn["connectable"] and conn["kind_title"] == "SimpleFIN Bridge"
    secret = tmp_path / "secrets" / "simplefin"
    assert secret.read_text().strip() == ACCESS_URL and oct(secret.stat().st_mode & 0o777) == "0o600"
    assert run is not None and _wait(svc, run["id"])["status"] == "done"
    assert sorted(link["status"] for link in svc.links("simplefin")) == ["unmapped"] * 3
    # the same id again needs `replace`, and is refused before another single-use token is spent
    with pytest.raises(ApiError) as e:
        svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
    assert e.value.status == 409 and "update its credential" in e.value.message and bridge.claims == 1

    # updating the credential keeps the name and the links, replaces the secret, and refreshes
    svc.db.execute("UPDATE connectors SET display_name='Our bank' WHERE id='simplefin'")
    conn, run = svc.update_credential("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
    assert bridge.claims == 2 and conn["name"] == "Our bank" and len(svc.links("simplefin")) == 3
    assert _wait(svc, run["id"])["status"] == "done"
    svc.db.execute(
        "UPDATE account_state SET max_balance_date='2026-08-25' WHERE connector_id='simplefin' AND external_id='ACT-ally-checking-1'"
    )
    svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, replace=True, discover=False, http=bridge.http())
    row = svc.db.one(
        "SELECT max_balance_date FROM account_state WHERE connector_id='simplefin' AND external_id='ACT-ally-checking-1'"
    )
    assert row["max_balance_date"] is None
    with pytest.raises(ApiError) as e:
        svc.update_credential("nope", {"setup_token": SETUP_TOKEN})
    assert e.value.status == 404


def test_a_finished_run_has_already_released_the_connection(app, svc, bridge):
    # A client polling for `done` acts at once, so race one against the moment the status is written (#227).
    svc.factories["simplefin"] = bridge.connector
    write_status = svc.db.execute
    seen = []

    def client(run_id):
        while svc.get_run(run_id)["status"] != "done":
            time.sleep(0.001)
        try:
            svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
        except ApiError as e:
            seen.append(e.message)

    def execute(sql, params=()):
        result = write_status(sql, params)
        if sql.startswith("UPDATE sync_runs SET status=?") and params[0] == "done":
            threading.Thread(target=client, args=(params[-1],), daemon=True).start()
            time.sleep(0.2)
        return result

    svc.db.execute = execute
    _, run = svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
    assert _wait(svc, run["id"])["status"] == "done"
    for _ in range(50):
        if seen:
            break
        time.sleep(0.1)
    assert "update its credential" in seen[0]


def test_connect_validates_before_spending_the_token(app, svc, bridge, tmp_path):
    cases = [
        (dict(kind="nope", values={}), 422, "unknown"),
        (dict(kind="bitcoin", values={}), 422, "on the server"),
        (dict(kind="simplefin", values={"setup_token": "  "}), 422, "Setup token is required"),
        (dict(kind="simplefin", values={"setup_token": SETUP_TOKEN}, connector_id="bad id!"), 422, "letters"),
        (dict(kind="simplefin", values={"setup_token": SETUP_TOKEN}, connector_id=MANUAL_ID), 409, "reserved"),
    ]
    for kwargs, status, text in cases:
        with pytest.raises(ApiError) as e:
            svc.connect(http=bridge.http(), **kwargs)
        assert e.value.status == status and text in e.value.message, kwargs
    svc.register("strike", display_name="Strike", connector_id="x", secret="k")
    with pytest.raises(ApiError) as e:  # replacing must not silently change a feed's kind
        svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, connector_id="x", replace=True, http=bridge.http())
    assert e.value.status == 409 and "is a strike feed" in e.value.message
    assert bridge.claims == 0

    # a failed claim stores nothing at all
    bad = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(403, text="nope")))
    with pytest.raises(ApiError) as e:
        svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bad)
    assert e.value.status == 422 and "claim failed" in e.value.message
    assert "simplefin" not in _ids(svc) and not (tmp_path / "secrets" / "simplefin").exists()


def test_connect_strike_checks_the_key_first(app, svc, tmp_path):
    with pytest.raises(ApiError) as e:
        svc.connect("strike", {"api_key": "sk-bad"}, http=strike_http())
    assert e.value.status == 422 and "rejected that API key" in e.value.message
    assert "strike" not in _ids(svc) and not (tmp_path / "secrets" / "strike").exists()

    svc.factories["strike"] = lambda: StrikeConnector(
        "strike", "unused", client=StrikeClient("sk-good", http=strike_http())
    )
    conn, run = svc.connect("strike", {"api_key": "sk-good"}, display_name="Strike (ours)", http=strike_http())
    assert conn["name"] == "Strike (ours)" and (tmp_path / "secrets" / "strike").read_text().strip() == "sk-good"
    assert _wait(svc, run["id"])["status"] == "done"
    assert sorted(link["external_id"] for link in svc.links("strike")) == ["btc", "usd"]


def test_connect_when_no_refresh_can_start(app, svc, bridge):
    svc.factories["simplefin"] = bridge.connector
    app.state.ctx.settings.sync_daily_budget = 0
    conn, run = svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
    assert run is None and conn["has_secret"]  # stored; the card says the budget is used up
    app.state.ctx.settings.sync_daily_budget = 20
    conn, run = svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, connector_id="sf2", http=bridge.http())
    assert conn["id"] == "sf2" and run is not None


def test_remove_forgets_the_feed_but_not_the_books(app, svc, bridge, tmp_path):
    ledger = app.state.ctx.ledger
    svc.factories["simplefin"] = bridge.connector
    _, run = svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
    _wait(svc, run["id"])
    add_accounts(app.state.ctx, [LEDGER])
    svc.set_link("simplefin", "ACT-ally-checking-1", ledger_account=LEDGER)
    run = svc.run("simplefin")
    assert run["status"] == "done" and run["txns_new"] == 3
    assertions = ledger.journal_dir / "imports" / "simplefin" / "assertions.journal"
    monthly = ledger.journal_dir / "imports" / "simplefin" / "2026-08.journal"
    assert "= $" in assertions.read_text() and "ext_id:simplefin:" in monthly.read_text()
    index_before = svc.db.one("SELECT COUNT(*) AS n FROM imported_txns WHERE connector_id='simplefin'")["n"]
    runs_before = svc.db.one("SELECT COUNT(*) AS n FROM sync_runs WHERE connector_id='simplefin'")["n"]

    for cid, status in ((MANUAL_ID, 409), ("nope", 404)):
        with pytest.raises(ApiError) as e:
            svc.remove(cid)
        assert e.value.status == status
    svc._active["simplefin"] = 999
    with pytest.raises(ApiError, match="is running"):
        svc.remove("simplefin")
    del svc._active["simplefin"]

    svc.remove("simplefin")
    assert "simplefin" not in _ids(svc) and "simplefin" not in svc._active and "simplefin" not in svc.factories
    assert not (tmp_path / "secrets" / "simplefin").exists()
    for table in ("account_links", "staged_accounts", "staged_txns", "account_state"):
        assert svc.db.one(f"SELECT COUNT(*) AS n FROM {table} WHERE connector_id='simplefin'")["n"] == 0, table
    assert svc.db.one("SELECT COUNT(*) AS n FROM sync_runs WHERE connector_id='simplefin'")["n"] == runs_before
    assert svc.db.one("SELECT COUNT(*) AS n FROM imported_txns WHERE connector_id='simplefin'")["n"] == index_before
    assert svc.list_runs(1)[0]["connector_id"] == "simplefin"  # history still reads
    # the journal keeps what was imported and asserts nothing for the gone feed; it still checks
    assert "ext_id:simplefin:" in monthly.read_text()
    assert (
        assertions.exists()
        and "= $" not in assertions.read_text()
        and "assertions.journal" in ledger.journal.read_text()
    )
    ledger.check()
    with pytest.raises(ApiError):
        svc.run("simplefin")

    # connecting the same id again finds the accounts but never re-imports what the books already hold
    svc.factories["simplefin"] = bridge.connector
    _, run = svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
    _wait(svc, run["id"])
    svc.set_link("simplefin", "ACT-ally-checking-1", ledger_account=LEDGER)
    run = svc.run("simplefin")
    assert run["status"] == "done" and run["txns_new"] == 0 and run["txns_skipped"] == 3


def test_connect_reserves_the_id_before_the_exchange(app, svc, bridge, tmp_path, monkeypatch):
    """Two requests (or processes) connecting the same unused id: only one may spend a single-use token."""
    seen = {}

    def during_exchange(cls, values, *, http=None):
        # while the first exchange is in flight the id is taken, hidden, and refuses a second connect
        seen["hidden"] = "simplefin" not in _ids(svc)
        with pytest.raises(ApiError) as e:
            svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
        seen["second"] = (e.value.status, e.value.message)
        raise ConnectorError("claim failed: HTTP 500")

    from tally_connectors.base import ConnectorError

    monkeypatch.setattr(SimpleFinConnector, "prepare_setup", classmethod(during_exchange))
    with pytest.raises(ApiError, match="claim failed"):
        svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
    assert seen["hidden"] and seen["second"][0] == 409 and "running" in seen["second"][1]
    assert bridge.claims == 0  # the second caller never reached the bridge
    # the failed exchange released the id: nothing is left behind and the id is free again
    assert svc.db.one("SELECT COUNT(*) AS n FROM connectors WHERE id='simplefin'")["n"] == 0
    monkeypatch.undo()
    svc.factories["simplefin"] = bridge.connector
    conn, run = svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
    assert conn["enabled"] and conn["has_secret"] and _wait(svc, run["id"])["status"] == "done"


def test_a_crashed_connect_is_swept_at_startup(app, svc):
    from tally_server.sync.service import PENDING_CONFIG

    svc.db.execute(
        "INSERT INTO connectors(id, kind, display_name, enabled, config_json, created_at) VALUES('sf9','simplefin','x',0,?,'t')",
        (PENDING_CONFIG,),
    )
    assert "sf9" not in _ids(svc)
    svc.ensure_builtin()  # what create_app runs
    assert svc.db.one("SELECT COUNT(*) AS n FROM connectors WHERE id='sf9'")["n"] == 0


def test_connect_reports_transport_failures_as_sentences(app, svc, tmp_path):
    def down(req: httpx.Request):
        raise httpx.ConnectError("name resolution failed", request=req)

    http = httpx.Client(transport=httpx.MockTransport(down))
    with pytest.raises(ApiError) as e:
        svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=http)
    assert e.value.status == 422 and "could not reach SimpleFIN Bridge" in e.value.message
    with pytest.raises(ApiError) as e:
        svc.connect("strike", {"api_key": "sk-x"}, http=http)
    assert e.value.status == 422 and "could not reach Strike" in e.value.message
    assert _ids(svc) == {MANUAL_ID} and not (tmp_path / "secrets").exists()


def test_remove_waits_for_a_sync_in_another_process(app, svc, bridge):
    """The daemon may be syncing while the operator removes the feed from the CLI: the run table is shared."""
    app.state.ctx.settings.sync_daily_budget = 0
    svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
    now = dt.datetime.now(dt.UTC)
    svc.db.execute(
        "INSERT INTO sync_runs(connector_id, started_at, status, dry_run) VALUES('simplefin', ?, 'running', 0)",
        (now.isoformat(timespec="seconds"),),
    )
    run_id = svc.db.one("SELECT MAX(id) AS id FROM sync_runs")["id"]
    with pytest.raises(ApiError) as e:
        svc.remove("simplefin")
    assert e.value.status == 409 and f"run {run_id}" in e.value.message
    # a run that has been "running" for hours belongs to a process that died; it must not block removal forever
    svc.db.execute(
        "UPDATE sync_runs SET started_at=? WHERE id=?",
        ((now - dt.timedelta(hours=7)).isoformat(timespec="seconds"), run_id),
    )
    svc.remove("simplefin")
    assert "simplefin" not in _ids(svc)


def test_remove_a_feed_that_never_ran(app, svc, bridge, tmp_path):
    app.state.ctx.settings.sync_daily_budget = 0
    svc.connect("simplefin", {"setup_token": SETUP_TOKEN}, http=bridge.http())
    svc.remove("simplefin")
    assert not (app.state.ctx.ledger.journal_dir / "imports").exists() and "simplefin" not in _ids(svc)


# ---------------------------------------------------------------------- API
def _person_bearer(app) -> str:
    users = app.state.ctx.users
    invite, _ = users.create_invite("Alice")
    with users.db.transaction():
        user = users.accept_invite(invite)
        users.add_passkey(user["id"], credential_id="cred-1", public_key=b"\x01", sign_count=0, name="Phone")
    _, raw = users.create_api_token(user["id"], "agent")
    return raw


def test_connect_api(api, app, svc, bridge, monkeypatch):
    monkeypatch.setattr(SimpleFinClient, "claim", staticmethod(lambda token, *, http=None: ACCESS_URL))
    svc.factories["simplefin"] = bridge.connector
    kinds = {k["kind"]: k for k in api.get("/v1/connectors/kinds").json()["kinds"]}
    assert kinds["simplefin"]["browser"] and kinds["simplefin"]["fields"][0] == {
        "name": "setup_token",
        "label": "Setup token",
        "secret": True,
        "placeholder": "Paste the one-time setup token",
        "help": kinds["simplefin"]["fields"][0]["help"],
    }
    assert kinds["bitcoin"] == {
        "kind": "bitcoin",
        "browser": True,
        "title": "Bitcoin wallet",
        "setup_url": "/v1/bitcoin/setups",
    }

    r = api.post("/v1/connectors", json={"kind": "simplefin", "values": {"setup_token": SETUP_TOKEN}})
    assert r.status_code == 201 and r.json()["connector"]["id"] == "simplefin" and r.json()["run"]["status"]
    assert ACCESS_URL not in r.text and SETUP_TOKEN not in r.text
    _wait(svc, r.json()["run"]["id"])
    assert (
        api.post("/v1/connectors", json={"kind": "simplefin", "values": {"setup_token": SETUP_TOKEN}}).status_code
        == 409
    )
    r = api.post("/v1/connectors", json={"kind": "bitcoin", "values": {}})
    assert r.status_code == 422 and "on the server" in r.json()["error"]["message"]
    r = api.put("/v1/connectors/simplefin/credential", json={"values": {"setup_token": SETUP_TOKEN}})
    assert r.status_code == 200 and r.json()["connector"]["id"] == "simplefin"
    if r.json()["run"]:
        _wait(svc, r.json()["run"]["id"])

    # a person's own token can read the kinds but not connect, re-key or remove
    me = TestClient(app, headers={"Authorization": f"Bearer {_person_bearer(app)}"})
    assert me.get("/v1/connectors/kinds").status_code == 200
    for r in (
        me.post("/v1/connectors", json={"kind": "strike", "values": {"api_key": "x"}}),
        me.put("/v1/connectors/simplefin/credential", json={"values": {"setup_token": "x"}}),
        me.delete("/v1/connectors/simplefin"),
    ):
        assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert "simplefin" in _ids(svc)

    assert api.delete("/v1/connectors/simplefin").json() == {"ok": True}
    assert api.get("/v1/connectors/simplefin/accounts").status_code == 404
    assert api.delete("/v1/connectors/simplefin").status_code == 404
    assert api.delete(f"/v1/connectors/{MANUAL_ID}").status_code == 409
