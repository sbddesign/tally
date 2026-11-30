"""Settings (a person's passkeys and tokens), People (the operator's invites) and the `users` CLI."""

import datetime as dt
import re

from fastapi.testclient import TestClient
from softauth import SoftAuthenticator
from tally_server import cli
from tally_server.app import create_app
from tally_server.settings import Settings
from test_passkeys_http import enrol, invite

HX = {"HX-Request": "true"}


def _alice(app, client):
    web = TestClient(app, base_url="https://testserver")
    auth = SoftAuthenticator()
    enrol(web, invite(client, "Alice"), auth)
    return web, auth


def test_settings_page_for_a_person(app, client):
    web, auth = _alice(app, client)
    r = web.get("/settings")
    assert r.status_code == 200 and "<title>Settings" in r.text and "Mac" in r.text
    assert 'data-passkey="add"' in r.text and "/static/passkeys.js" in r.text
    assert 'href="/settings"' in r.text and ">Alice</span>" in r.text  # the rail shows who is signed in
    assert 'href="/users"' not in r.text

    # rename, and refuse to remove the only passkey
    r = web.post("/settings/passkeys/1/rename", data={"name": "MacBook"}, headers=HX)
    assert r.status_code == 200 and 'value="MacBook"' in r.text and "<html" not in r.text
    r = web.post("/settings/passkeys/1/remove", headers=HX)
    assert "only passkey" in r.text and len(app.state.ctx.users.passkeys_for(1)) == 1
    r = web.post("/settings/passkeys/99/rename", data={"name": "x"}, headers=HX)
    assert "not yours" in r.text

    # a token is shown once and works as Alice
    r = web.post("/settings/tokens", data={"name": "laptop"}, headers=HX)
    token = re.search(r"tally_[A-Za-z0-9_-]{20,}", r.text).group(0)
    assert "be shown again" in r.text and "install.sh" in r.text
    as_alice = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    assert as_alice.get("/v1/me").json() == {"kind": "user", "name": "Alice", "via": "bearer-personal", "user_id": 1}
    r = web.get("/settings")
    assert ">laptop<" in r.text and token not in r.text
    r = web.post("/settings/tokens", data={"name": "  "}, headers=HX)
    assert "name is required" in r.text
    r = web.post("/settings/tokens/1/revoke", headers=HX)
    assert ">laptop<" not in r.text and "No tokens yet" in r.text
    assert as_alice.get("/v1/me").status_code == 401
    assert "already revoked" in web.post("/settings/tokens/1/revoke", headers=HX).text


def test_settings_page_for_the_operator(client, anon):
    r = client.get("/settings")
    assert r.status_code == 200 and "shared API key" in r.text and 'href="/users"' in r.text
    assert "data-passkey" not in r.text
    r = client.post("/settings/tokens", data={"name": "x"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "no_user"
    assert anon.get("/settings", follow_redirects=False).status_code == 303


def test_people_page(app, client, anon):
    assert anon.get("/users", follow_redirects=False).status_code == 303
    web, _ = _alice(app, client)
    r = web.get("/users")
    assert r.status_code == 403 and "Only the shared API key" in r.text
    assert web.post("/users/invites", data={"name": "Eve"}).status_code == 403
    assert web.get("/users", headers=HX).status_code == 403

    r = client.get("/users")
    assert r.status_code == 200 and "Invite someone" in r.text and "Alice" in r.text and 'href="/users"' in r.text
    assert ">People</span>" in r.text and "Pending invites" in r.text

    r = client.post("/users/invites", data={"name": "Bob"}, headers=HX)
    url = re.search(r"https://tally\.test/invite/[A-Za-z0-9_-]+", r.text).group(0)
    assert "Invite link for Bob" in r.text and 'data-copy="#invite-url"' in r.text
    assert ">Bob<" in r.text.split("Pending invites")[1]
    r = client.post("/users/invites", data={"name": "bob"}, headers=HX)
    assert "already has a pending invite" in r.text
    r = client.post("/users/invites", data={"name": ""}, headers=HX)
    assert "name is required" in r.text

    bob_web = TestClient(app, base_url="https://testserver")
    enrol(bob_web, url.rsplit("/", 1)[1], SoftAuthenticator(), name="Pixel")
    r = client.get("/users")
    joined, pending = r.text.split("Pending invites")
    assert ">Bob<" in joined and "Bob" not in pending and "None." in pending

    r = client.post("/users/invites", data={"name": "Carol"}, headers=HX)
    carol = app.state.ctx.users.list_invites()[0]
    assert carol["name"] == "Carol"
    r = client.post(f"/users/invites/{carol['id']}/revoke", headers=HX)
    assert "Carol" not in r.text
    assert "already used or revoked" in client.post(f"/users/invites/{carol['id']}/revoke", headers=HX).text

    bob = app.state.ctx.users.user_by_name("Bob")
    r = client.post(f"/users/{bob['id']}/remove", headers=HX)
    assert ">Bob<" not in r.text and ">Alice<" in r.text
    assert bob_web.get("/", follow_redirects=False).status_code == 303  # signed out on the spot
    assert "already removed" in client.post(f"/users/{bob['id']}/remove", headers=HX).text


def test_phone_foot_links(app, client):
    assert 'href="/b/default/users"' in client.get("/books").text
    web, _ = _alice(app, client)
    r = web.get("/books")
    assert 'href="/b/default/settings"' in r.text and "not rebuildable" in r.text


def _env(monkeypatch, tmp_path):
    monkeypatch.setenv("TALLY_API_TOKEN", "t")
    monkeypatch.setenv("TALLY_JOURNAL_DIR", str(tmp_path / "journal"))
    monkeypatch.setenv("TALLY_DB", str(tmp_path / "tally.db"))
    monkeypatch.setenv("TALLY_SECRETS_DIR", str(tmp_path / "secrets"))
    monkeypatch.setenv("TALLY_SCHEDULER", "off")
    monkeypatch.setenv("TALLY_TODAY", dt.date(2026, 8, 24).isoformat())
    monkeypatch.setenv("TALLY_PUBLIC_URL", "https://tally.test/")


def test_users_cli(monkeypatch, tmp_path, capsys):
    _env(monkeypatch, tmp_path)
    assert cli.main(["users", "invite", "Bob"]) == 0
    out, err = capsys.readouterr()
    assert out.startswith("https://tally.test/invite/") and "for Bob" in err and "TALLY_PUBLIC_URL" not in err
    token = out.strip().rsplit("/", 1)[1]
    assert cli.main(["users", "invite", "bob"]) == 2 and "pending invite" in capsys.readouterr().err
    assert cli.main(["users", "invites"]) == 0 and "Bob" in capsys.readouterr().out
    assert cli.main(["users", "list"]) == 0 and capsys.readouterr().out == ""

    # accept the invite the way the web layer does, against the same database file
    users = create_app(Settings()).state.ctx.users
    inv, state = users.invite_by_token(token)
    assert state == "ok"
    with users.db.transaction():
        bob = users.accept_invite(inv)
        users.add_passkey(bob["id"], credential_id="c", public_key=b"k", sign_count=0, name="Phone")
    users.db.close()

    assert cli.main(["users", "list"]) == 0
    out = capsys.readouterr().out
    assert "Bob" in out and "passkeys=1" in out
    assert cli.main(["users", "invites"]) == 0 and capsys.readouterr().out == ""
    assert cli.main(["users", "remove", "Bob"]) == 0 and "removed Bob" in capsys.readouterr().out
    assert cli.main(["users", "remove", "Bob"]) == 2 and "no such user" in capsys.readouterr().err
    assert cli.main(["users", "revoke-invite", "42"]) == 2

    monkeypatch.setenv("TALLY_PUBLIC_URL", "")
    assert cli.main(["users", "invite", "Carol"]) == 0
    out, err = capsys.readouterr()
    assert out.startswith("/invite/") and "TALLY_PUBLIC_URL is not set" in err
