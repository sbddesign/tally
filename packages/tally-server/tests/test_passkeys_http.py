"""Invite link → passkey → session, over HTTP, exactly as passkeys.js drives it."""

import pytest
from fastapi.testclient import TestClient
from softauth import SoftAuthenticator

ORIGIN = "https://tally.test"


@pytest.fixture
def web(app):
    # An https base URL: the cookie jar would drop the Secure session cookie over http://testserver.
    return TestClient(app, base_url="https://testserver")


def invite(client, name: str) -> str:
    return client.post("/v1/users/invites", json={"name": name}).json()["token"]


def enrol(web, token: str, auth: SoftAuthenticator, name: str = "Mac") -> dict:
    opts = web.post("/webauthn/register/options", json={"invite": token})
    assert opts.status_code == 200, opts.text
    cred = auth.create(opts.json(), ORIGIN)
    r = web.post("/webauthn/register/verify", json={"invite": token, "name": name, "credential": cred})
    assert r.status_code == 200, r.text
    return r.json()


def test_invite_page(client, web, app):
    token = invite(client, "Alice")
    r = web.get(f"/invite/{token}")
    assert r.status_code == 200 and "Welcome, Alice" in r.text
    assert f'data-passkey="register" data-invite="{token}"' in r.text and "/static/passkeys.js" in r.text
    assert 'name="passkey_name"' in r.text and "expires on" in r.text
    r = web.get("/invite/not-a-token")
    assert r.status_code == 404 and "not valid" in r.text and "passkeys.js" not in r.text
    inv = app.state.ctx.users.invite_by_token(token)[0]
    assert client.delete(f"/v1/users/invites/{inv['id']}").status_code == 200
    r = web.get(f"/invite/{token}")
    assert r.status_code == 410 and "cancelled" in r.text


def test_register_over_http(client, web, app):
    token = invite(client, "Alice")
    auth = SoftAuthenticator()
    opts = web.post("/webauthn/register/options", json={"invite": token}).json()
    assert opts["user"]["name"] == "Alice" and opts["rp"]["id"] == "tally.test"
    cred = auth.create(opts, ORIGIN)
    r = web.post("/webauthn/register/verify", json={"invite": token, "name": "Mac", "credential": cred})
    assert r.status_code == 200 and r.json() == {"ok": True, "redirect": "/", "name": "Alice"}
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("tally_session=") and "HttpOnly" in cookie and "Secure" in cookie
    assert "samesite=lax" in cookie.lower() and f"Max-Age={90 * 86400}" in cookie

    # the jar kept the session: the UI and the API both know Alice now
    assert web.get("/b/default/", follow_redirects=False).status_code == 200
    assert web.get("/v1/me").json() == {"kind": "user", "name": "Alice", "via": "session", "user_id": 1}
    users = app.state.ctx.users
    keys = users.passkeys_for(1)
    assert len(keys) == 1 and keys[0]["name"] == "Mac" and keys[0]["credential_id"] == auth.id
    assert keys[0]["transports"] == '["internal"]'

    # the invite is spent, for the page and for the endpoints alike
    r = web.get(f"/invite/{token}")
    assert r.status_code == 410 and "already been used" in r.text
    r = web.post("/webauthn/register/options", json={"invite": token})
    assert r.status_code == 410 and r.json()["error"]["code"] == "invite_used"
    assert web.post("/webauthn/register/verify", json={"invite": token, "credential": cred}).status_code == 410


def test_rejected_registration_leaves_no_user(client, web, app):
    token = invite(client, "Alice")
    auth = SoftAuthenticator()
    opts = web.post("/webauthn/register/options", json={"invite": token}).json()
    bad = auth.create(opts, "https://evil.test")
    r = web.post("/webauthn/register/verify", json={"invite": token, "credential": bad})
    assert r.status_code == 400 and r.json()["error"]["code"] == "passkey_rejected"
    assert app.state.ctx.users.list_users() == [] and app.state.ctx.users.invite_by_token(token)[1] == "ok"
    assert "set-cookie" not in r.headers
    # a second try with a fresh challenge works
    enrol(web, token, auth)
    assert [u["name"] for u in app.state.ctx.users.list_users()] == ["Alice"]


def test_invite_revoked_mid_ceremony(client, web, app):
    """The operator revokes while the invitee's browser is busy with Touch ID: the claim inside the transaction
    refuses, nothing is created, and the challenge is gone."""
    token = invite(client, "Alice")
    auth = SoftAuthenticator()
    opts = web.post("/webauthn/register/options", json={"invite": token}).json()
    cred = auth.create(opts, ORIGIN)
    users = app.state.ctx.users
    inv = users.invite_by_token(token)[0]
    users.db.execute("UPDATE invites SET revoked_at = NULL, used_at = NULL WHERE id = ?", (inv["id"],))
    real_live = __import__("tally_server.ui.passkeys", fromlist=["live_invite"]).live_invite

    def revoke_after_check(c, raw):  # the revoke lands between the pre-check and the transaction
        row = real_live(c, raw)
        users.revoke_invite(row["id"])
        return row

    import tally_server.ui.passkeys as ui_passkeys

    ui_passkeys.live_invite, saved = revoke_after_check, ui_passkeys.live_invite
    try:
        r = web.post("/webauthn/register/verify", json={"invite": token, "name": "Mac", "credential": cred})
    finally:
        ui_passkeys.live_invite = saved
    assert r.status_code == 410 and r.json()["error"]["code"] == "invite_gone"
    assert users.list_users() == [] and users.passkey_by_credential_id(auth.id) is None
    assert "set-cookie" not in r.headers and users.invite_by_token(token)[1] == "revoked"


def test_login_over_http(client, web, app):
    auth = SoftAuthenticator()
    enrol(web, invite(client, "Alice"), auth)
    r = web.post("/logout", follow_redirects=False)
    assert r.status_code == 303 and web.get("/", follow_redirects=False).status_code == 303

    opts = web.post("/webauthn/login/options")
    assert opts.status_code == 200 and opts.json()["rpId"] == "tally.test"
    r = web.post("/webauthn/login/verify", json={"credential": auth.get(opts.json(), ORIGIN)})
    assert r.status_code == 200 and r.json()["name"] == "Alice" and "tally_session=" in r.headers["set-cookie"]
    assert web.get("/v1/today").status_code == 200 and web.get("/b/default/", follow_redirects=False).status_code == 200

    stranger = SoftAuthenticator()
    r = web.post(
        "/webauthn/login/verify", json={"credential": stranger.get(web.post("/webauthn/login/options").json(), ORIGIN)}
    )
    assert r.status_code == 401 and r.json()["error"]["code"] == "unknown_passkey"
    r = web.post(
        "/webauthn/login/verify",
        json={"credential": auth.get(web.post("/webauthn/login/options").json(), "https://evil.test")},
    )
    assert r.status_code == 401 and r.json()["error"]["code"] == "passkey_rejected"
    assert web.post("/webauthn/login/verify", json={"credential": {}}).status_code == 400
    assert web.post("/webauthn/login/verify", json={}).status_code == 422


def test_add_a_second_passkey_while_signed_in(client, web, app):
    first = SoftAuthenticator()
    enrol(web, invite(client, "Alice"), first)
    opts = web.post("/webauthn/register/options", json={})
    assert opts.status_code == 200
    assert [x["id"] for x in opts.json()["excludeCredentials"]] == [first.id]
    second = SoftAuthenticator()
    cred = second.create(opts.json(), ORIGIN)
    r = web.post("/webauthn/register/verify", json={"name": "YubiKey", "credential": cred})
    assert r.status_code == 200 and r.json()["redirect"] == "/settings" and "set-cookie" not in r.headers
    assert [k["name"] for k in app.state.ctx.users.passkeys_for(1)] == ["Mac", "YubiKey"]

    anon = TestClient(app, base_url="https://testserver")
    assert anon.post("/webauthn/register/options", json={}).status_code == 401
    op = TestClient(app, headers={"Authorization": "Bearer test-token"})
    assert op.post("/webauthn/register/options", json={}).status_code == 401  # the shared key has no passkeys


def test_login_page_offers_passkeys(web):
    r = web.get("/login")
    assert 'data-passkey="login"' in r.text and "/static/passkeys.js" in r.text
    assert 'name="token"' in r.text and 'type="password"' in r.text  # the key still works
    assert "Passkeys work at https://tally.test" in r.text  # Host is testserver, not the public host
    r = web.get("/login", headers={"host": "tally.test"})
    assert "Passkeys work at" not in r.text
    r = web.post("/login", data={"token": "wrong"})
    assert "not correct" in r.text and "<details" in r.text and " open>" in r.text


def test_everything_off_without_public_url(app, client):
    app.state.ctx.settings.public_url = ""
    web = TestClient(app)
    r = web.get("/login")
    assert "data-passkey" not in r.text and "TALLY_PUBLIC_URL" in r.text and "passkeys.js" not in r.text
    for path, body in (
        ("/webauthn/register/options", {"invite": "x"}),
        ("/webauthn/register/verify", {"invite": "x", "credential": {}}),
        ("/webauthn/login/options", {}),
        ("/webauthn/login/verify", {"credential": {}}),
    ):
        r = web.post(path, json=body)
        assert r.status_code == 409 and r.json()["error"]["code"] == "passkeys_unavailable", path
    token = invite(client, "Alice")
    r = web.get(f"/invite/{token}")
    assert r.status_code == 409 and "Passkeys are off" in r.text

    # set, but to something a browser cannot use: same behaviour, and the reason is on the operator's pages
    app.state.ctx.settings.public_url = "http://100.1.2.3:8420"
    assert web.get("/login").text.count("data-passkey") == 0 and "see the server log" in web.get("/login").text
    assert web.post("/webauthn/login/options").status_code == 409
    assert "IP address" in client.get("/users").text
    assert "IP address" in client.post("/v1/users/invites", json={"name": "Bob"}).json()["warning"]
