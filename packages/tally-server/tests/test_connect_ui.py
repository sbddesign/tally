"""The Feeds page for connecting feeds: operator-only pages and buttons, a person sees none of it."""

import base64
import datetime as dt
import json
import time
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from tally_connectors.base import ConnectorError
from tally_connectors.simplefin.client import SimpleFinClient
from tally_connectors.simplefin.connector import SimpleFinConnector
from tally_server.app import create_app
from tally_server.settings import Settings
from tally_server.sync.service import MANUAL_ID

FIXTURES = Path(__file__).resolve().parents[2] / "tally-connectors" / "tests" / "fixtures"
TOKEN = "t"
HX = {"HX-Request": "true"}
ACCESS_URL = "https://u:p@bridge.test/simplefin"
SETUP_TOKEN = base64.b64encode(b"https://bridge.test/claim/abc").decode()


class FakeBridge:
    def __init__(self):
        self.data = json.loads((FIXTURES / "simplefin_accounts.json").read_text())

    def connector(self, connector_id: str = "simplefin"):
        http = httpx.Client(transport=httpx.MockTransport(lambda req: httpx.Response(200, json=self.data)))
        return SimpleFinConnector(connector_id, "unused", client=SimpleFinClient(ACCESS_URL, http=http))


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
        today=dt.date(2026, 8, 24),
        public_url="https://tally.test",
    )
    app = create_app(s)
    app.state.ctx.sync.factories["simplefin"] = FakeBridge().connector
    return app


@pytest.fixture
def op(app):
    c = TestClient(app)
    c.cookies.set("tally_token", TOKEN)
    return c


@pytest.fixture
def person(app):
    """A household member signed in with a passkey: a forged session, no ceremony needed."""
    users = app.state.ctx.users
    invite, _ = users.create_invite("Alice")
    with users.db.transaction():
        user = users.accept_invite(invite)
        users.add_passkey(user["id"], credential_id="cred-1", public_key=b"\x01", sign_count=0, name="Phone")
    c = TestClient(app, base_url="https://testserver")
    c.cookies.set("tally_session", users.create_session(user["id"]))
    return c


@pytest.fixture
def claim_ok(monkeypatch):
    monkeypatch.setattr(SimpleFinClient, "claim", staticmethod(lambda token, *, http=None: ACCESS_URL))


def _wait(app, run_id: int) -> None:
    svc = app.state.ctx.sync
    for _ in range(50):
        if svc.get_run(run_id)["status"] not in ("queued", "running"):
            return
        time.sleep(0.1)
    raise AssertionError("run never finished")


def test_feeds_lede_sits_inside_the_page(op):
    """The shared-connections note inherits .page padding; it must not sit flush against the rail."""
    r = op.get("/b/default/connectors")
    assert r.status_code == 200
    page = r.text[r.text.index('<div class="page page-wide">') :]
    lede = (
        '<p class="lede">Connections are shared. Refreshing a connection updates every book '
        "with an account assigned to it.</p>"
    )
    assert lede in page
    assert page.index("page-head") < page.index(lede)


def test_operator_connects_a_feed_from_the_browser(app, op, claim_ok, tmp_path):
    r = op.get("/b/default/connectors")
    assert r.status_code == 200 and 'href="/b/default/connectors/new"' in r.text and "No feeds yet" in r.text
    assert "Connect one: SimpleFIN Bridge" in r.text and "tally-server simplefin claim" not in r.text

    r = op.get("/b/default/connectors/new")
    assert r.status_code == 200 and "SimpleFIN Bridge" in r.text and "Strike" in r.text
    assert (
        'href="/b/default/connectors/new/simplefin"' in r.text and 'href="/b/default/connectors/new/strike"' in r.text
    )
    assert 'href="/b/default/connectors/new/bitcoin"' in r.text
    assert "filedrop" not in r.text  # manual accounts live on Balances
    assert op.get("/b/default/connectors/new/bitcoin").status_code == 200

    r = op.get("/b/default/connectors/new/simplefin")
    assert r.status_code == 200 and 'action="/b/default/connectors"' in r.text
    assert 'type="password" name="setup_token"' in r.text and 'autocomplete="new-password"' in r.text
    assert 'name="id" value="simplefin"' in r.text

    # validation errors come back on the form at 200, and the pasted value is never echoed
    r = op.post("/b/default/connectors", data={"kind": "simplefin", "setup_token": "   "})
    assert r.status_code == 200 and "Setup token is required" in r.text and 'name="setup_token"' in r.text
    r = op.post("/b/default/connectors", data={"kind": "simplefin", "setup_token": SETUP_TOKEN, "id": "bad id"})
    assert r.status_code == 200 and "letters, digits" in r.text and SETUP_TOKEN not in r.text
    assert op.get("/b/default/connectors/nope/credential").status_code == 404

    r = op.post("/b/default/connectors", data={"kind": "simplefin", "setup_token": SETUP_TOKEN}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/b/default/connectors#connector-simplefin"
    assert (tmp_path / "secrets" / "simplefin").read_text().strip() == ACCESS_URL
    svc = app.state.ctx.sync
    _wait(app, svc.list_runs(1)[0]["id"])
    r = op.get("/b/default/connectors")
    assert 'id="connector-simplefin"' in r.text and "SimpleFIN Bridge" in r.text and "No feeds yet" not in r.text
    assert (
        'href="/b/default/connectors/simplefin/credential"' in r.text
        and 'href="/b/default/connectors/simplefin/disconnect"' in r.text
    )
    assert "Disconnect feed" in r.text and "Interest Checking" in r.text  # discovered accounts are already listed
    assert 'hx-post="/b/default/connectors/manual/remove"' not in r.text  # the built-in feed has no such buttons
    r = op.get("/b/default/connectors/new")
    assert 'href="/b/default/connectors/simplefin/credential"' in r.text and "Add another" in r.text

    # a second feed of the same kind under its default id is refused, not silently replaced
    r = op.post("/b/default/connectors", data={"kind": "simplefin", "setup_token": SETUP_TOKEN})
    assert r.status_code == 200 and "already exists" in r.text

    # update the credential
    r = op.get("/b/default/connectors/simplefin/credential")
    assert r.status_code == 200 and "Update the credential" in r.text and 'name="id"' not in r.text
    r = op.post("/b/default/connectors/simplefin/credential", data={"setup_token": SETUP_TOKEN}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/b/default/connectors#connector-simplefin"
    if (run := svc.list_runs(1)[0])["status"] in ("queued", "running"):
        _wait(app, run["id"])
    r = op.post("/b/default/connectors/simplefin/credential", data={"setup_token": ""})
    assert r.status_code == 200 and "Setup token is required" in r.text

    # remove: htmx gets a redirect header, a plain form a 303; errors are the partial at 200
    r = op.post("/b/default/connectors/nope/remove", headers=HX)
    assert r.status_code == 200 and 'class="error"' in r.text and "no connector" in r.text
    r = op.post(f"/b/default/connectors/{MANUAL_ID}/remove", headers=HX)
    assert r.status_code == 200 and "cannot be removed" in r.text
    r = op.post("/b/default/connectors/simplefin/remove", headers=HX)
    assert r.status_code == 200 and r.headers["HX-Redirect"] == "/b/default/connectors"
    assert "simplefin" not in {c["id"] for c in svc.list_connectors()}
    assert not (tmp_path / "secrets" / "simplefin").exists()
    assert 'id="connector-simplefin"' not in op.get("/b/default/connectors").text


def test_a_bad_claim_shows_the_error_and_stores_nothing(app, op, monkeypatch, tmp_path):
    def boom(token, *, http=None):
        raise ConnectorError("claim failed: HTTP 403 nope")

    monkeypatch.setattr(SimpleFinClient, "claim", staticmethod(boom))
    r = op.post("/b/default/connectors", data={"kind": "simplefin", "setup_token": SETUP_TOKEN})
    assert r.status_code == 200 and "claim failed" in r.text and SETUP_TOKEN not in r.text
    assert not (tmp_path / "secrets" / "simplefin").exists()
    assert "simplefin" not in {c["id"] for c in app.state.ctx.sync.list_connectors()}


def test_missing_credential_points_operators_at_the_form(app, op, person):
    svc = app.state.ctx.sync
    svc.register("strike", display_name="Strike", connector_id="strike", secret=None)  # no secret file
    r = op.get("/b/default/connectors")
    assert "No stored credential" in r.text and 'href="/b/default/connectors/strike/credential"' in r.text
    assert 'title="Add the credential first"' in r.text
    r = person.get("/b/default/connectors")
    assert "No stored credential" in r.text and "Whoever runs the server" in r.text
    assert 'href="/b/default/connectors/strike/credential"' not in r.text


def test_a_person_cannot_connect_or_remove(app, op, person, claim_ok):
    op.post("/b/default/connectors", data={"kind": "simplefin", "setup_token": SETUP_TOKEN})
    _wait(app, app.state.ctx.sync.list_runs(1)[0]["id"])
    r = person.get("/b/default/connectors")
    assert r.status_code == 200 and 'id="connector-simplefin"' in r.text
    assert 'href="/b/default/connectors/new"' not in r.text and "/remove" not in r.text and "/credential" not in r.text
    for r in (
        person.get("/b/default/connectors/new"),
        person.get("/b/default/connectors/new/simplefin"),
        person.post("/b/default/connectors", data={"kind": "strike", "api_key": "x"}),
        person.get("/b/default/connectors/simplefin/credential"),
        person.post("/b/default/connectors/simplefin/credential", data={"setup_token": "x"}),
        person.post("/b/default/connectors/simplefin/remove", headers=HX),
    ):
        assert r.status_code == 403 and "Only the shared API key" in r.text
    assert "simplefin" in {c["id"] for c in app.state.ctx.sync.list_connectors()}
    # refreshing, linking and uploading stay open to everyone
    assert person.post("/b/default/connectors/simplefin/sync", headers=HX).status_code == 200


def test_disconnected_history_reconnect_and_permissions(app, op, person):
    svc = app.state.ctx.sync
    svc.register("simplefin", display_name="Household bank", connector_id="simplefin", secret="private-value")
    svc.remove("simplefin")
    html = op.get("/b/default/connectors").text
    assert "Disconnected feeds" in html and "Household bank" in html
    assert 'href="/b/default/connectors/simplefin/reconnect"' in html
    assert "private-value" not in html
    form = op.get("/b/default/connectors/simplefin/reconnect").text
    assert "Reconnect Household bank" in form and 'name="id" value="simplefin" readonly' in form
    assert "private-value" not in form
    member = person.get("/b/default/connectors").text
    assert "Disconnected feeds" in member and "/reconnect" not in member
    for route in ("disconnect", "reconnect"):
        assert person.get(f"/b/default/connectors/simplefin/{route}").status_code == 403


def test_reconnect_errors_keep_identity_and_context(app, op):
    svc = app.state.ctx.sync
    for kind, path, label in (
        ("simplefin", "/connectors", "Reconnect"),
        ("bitcoin", "/bitcoin/setups", "Reconnect a Bitcoin wallet"),
    ):
        cid = "old-" + kind
        svc.register(kind, display_name="Old feed", connector_id=cid, secret="synthetic")
        svc.remove(cid)
        response = op.post(
            "/b/default" + path, data={"kind": kind, "reconnect_id": cid, "id": "changed-id", "name": "Old feed"}
        )
        assert response.status_code == 200
        assert label in response.text
        assert f'name="id" value="{cid}" readonly' in response.text
        assert f'name="reconnect_id" value="{cid}"' in response.text
        assert "original ID stays fixed" in response.text
        assert not svc.db.one("SELECT 1 FROM connectors WHERE id='changed-id'")
