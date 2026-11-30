"""The user directory: invites, users, passkeys, sessions and personal tokens at the service level."""

import pytest
from tally_server.errors import ApiError
from tally_server.settings import Settings
from tally_server.users import TOKEN_PREFIX, UserService


@pytest.fixture
def users(app) -> UserService:
    return app.state.ctx.users


def _register(users: UserService, name: str, cred: str = "cred-1") -> dict:
    """Shortcut for the accepted-invite path without a WebAuthn ceremony."""
    invite, raw = users.create_invite(name)
    with users.db.transaction():
        user = users.accept_invite(invite)
        users.add_passkey(user["id"], credential_id=cred, public_key=b"\x01", sign_count=0, name="Phone")
    return user


# ------------------------------------------------------------------ settings
def test_public_url_derivations():
    s = Settings(token="t", public_url="https://tally.example.ts.net/")
    assert s.passkeys_enabled and s.rp_id == "tally.example.ts.net" and s.origin == "https://tally.example.ts.net"
    assert s.public_https and s.passkey_warning is None and s.public_url.endswith("ts.net")
    s = Settings(token="t", public_url="http://localhost:8420")
    assert s.rp_id == "localhost" and s.origin == "http://localhost:8420" and s.passkey_warning is None
    assert s.passkeys_enabled and s.public_host == "localhost:8420" and not s.public_https
    # browsers never write a default port into Origin or clientDataJSON.origin
    s = Settings(token="t", public_url="https://Tally.Example:443/")
    assert s.origin == "https://tally.example" and s.public_host == "tally.example" and s.passkeys_enabled
    s = Settings(token="t", public_url="https://tally.example:8443")
    assert s.origin == "https://tally.example:8443" and s.public_host == "tally.example:8443"
    assert Settings(token="t", public_url="http://localhost:80").origin == "http://localhost"
    # no IP literal is a relying party, loopback included; plain http only on localhost
    for url in ("http://100.1.2.3:8420", "http://127.0.0.1:8420", "https://10.0.0.5", "http://[::1]:8420"):
        s = Settings(token="t", public_url=url)
        assert "IP address" in s.passkey_warning and not s.passkeys_enabled, url
    s = Settings(token="t", public_url="http://homeserver:8420")
    assert "https" in s.passkey_warning and not s.passkeys_enabled
    s = Settings(token="t", public_url="")
    assert not s.passkeys_enabled and s.rp_id == "" and s.origin == "" and s.passkey_warning is None
    with pytest.raises(SystemExit):
        Settings(token="t", public_url="tally.example").validate()
    Settings(token="t", public_url="https://tally.example").validate()


# ------------------------------------------------------------------- invites
def test_invite_lifecycle(users):
    invite, raw = users.create_invite("  Alice   Smith ")
    assert invite["name"] == "Alice Smith" and len(invite["handle"]) == 32 and raw not in str(invite)
    assert users.invite_url(raw) == f"https://tally.test/invite/{raw}"
    row, state = users.invite_by_token(raw)
    assert state == "ok" and row["id"] == invite["id"]
    assert users.invite_by_token("nope") == (None, "unknown")
    assert [i["id"] for i in users.list_invites()] == [invite["id"]]
    with pytest.raises(ApiError) as e:
        users.create_invite("alice smith")  # case-insensitive duplicate of a pending invite
    assert e.value.status == 409
    with pytest.raises(ApiError):
        users.create_invite("   ")

    user = users.accept_invite(invite)
    assert user["name"] == "Alice Smith" and user["handle"] == invite["handle"]
    assert users.invite_by_token(raw)[1] == "used" and users.list_invites() == []
    assert users.get_invite(invite["id"])["user_id"] == user["id"]
    with pytest.raises(ApiError) as e:
        users.accept_invite(invite)  # a stale row: the claim is conditional, so nothing happens twice
    assert e.value.status == 410 and len(users.list_users()) == 1
    with pytest.raises(ApiError) as e:
        users.create_invite("ALICE SMITH")  # now a user
    assert "already a user" in e.value.message

    _, raw2 = users.create_invite("Bob")
    inv2 = users.invite_by_token(raw2)[0]
    assert users.revoke_invite(inv2["id"]) and not users.revoke_invite(inv2["id"])
    assert users.invite_by_token(raw2)[1] == "revoked"

    _, raw3 = users.create_invite("Carol")
    users.db.execute("UPDATE invites SET expires_at = '2000-01-01T00:00:00+00:00' WHERE token_hash != ''")
    assert users.invite_by_token(raw3)[1] == "expired" and users.list_invites() == []
    assert len(users.list_invites(pending_only=False)) == 3


def test_relative_invite_url_without_public_url(app):
    app.state.ctx.settings.public_url = ""
    assert app.state.ctx.users.invite_url("abc") == "/invite/abc"


# -------------------------------------------------------------------- users
def test_remove_user_cascades(users):
    alice = _register(users, "Alice")
    session = users.create_session(alice["id"])
    _, token = users.create_api_token(alice["id"], "laptop")
    assert users.list_users()[0] == {**users.list_users()[0], "name": "Alice", "passkeys": 1, "tokens": 1}
    assert users.session_principal(session) == {"id": alice["id"], "name": "Alice"}
    assert users.api_token_principal(token) == {"id": alice["id"], "name": "Alice"}

    assert users.remove_user(alice["id"]) and not users.remove_user(alice["id"])
    assert users.list_users() == [] and users.passkeys_for(alice["id"]) == []
    assert users.session_principal(session) is None and users.api_token_principal(token) is None
    assert users.db.query("SELECT * FROM sessions") == [] and users.db.query("SELECT * FROM api_tokens") == []
    assert users.list_invites(pending_only=False)[0]["user_id"] is None  # ON DELETE SET NULL keeps the audit row


# ----------------------------------------------------------------- passkeys
def test_passkeys(users):
    alice = _register(users, "Alice", cred="c1")
    found = users.passkey_by_credential_id("c1")
    assert found["user_name"] == "Alice" and found["user_handle"] == alice["handle"] and found["sign_count"] == 0
    assert users.passkey_by_credential_id("c2") is None
    with pytest.raises(ApiError) as e:
        users.add_passkey(alice["id"], credential_id="c1", public_key=b"\x02", sign_count=0, name="dup")
    assert e.value.status == 409

    users.touch_passkey(found["id"], 7)
    assert users.passkey_by_credential_id("c1")["sign_count"] == 7
    assert users.passkey_by_credential_id("c1")["last_used_at"]

    with pytest.raises(ApiError) as e:
        users.remove_passkey(alice["id"], found["id"])
    assert e.value.code == "last_passkey"
    second = users.add_passkey(
        alice["id"], credential_id="c2", public_key=b"\x02", sign_count=0, name="", transports=["internal"]
    )
    assert second["name"] == "Passkey" and second["transports"] == '["internal"]'
    assert users.rename_passkey(alice["id"], second["id"], "YubiKey")
    assert not users.rename_passkey(alice["id"] + 99, second["id"], "x")
    assert [p["name"] for p in users.passkeys_for(alice["id"])] == ["Phone", "YubiKey"]
    assert users.remove_passkey(alice["id"], found["id"])
    assert not users.remove_passkey(alice["id"], found["id"])
    assert [p["credential_id"] for p in users.passkeys_for(alice["id"])] == ["c2"]


# ----------------------------------------------------------------- sessions
def test_sessions_and_tokens(users):
    alice = _register(users, "Alice")
    raw = users.create_session(alice["id"])
    assert users.session_principal(raw) == {"id": alice["id"], "name": "Alice"}
    assert users.session_principal("bogus") is None and users.session_principal("") is None
    assert users.get_user(alice["id"])["last_seen_at"]
    users.db.execute("UPDATE sessions SET expires_at = '2000-01-01T00:00:00+00:00'")
    assert users.session_principal(raw) is None and users.db.query("SELECT * FROM sessions") == []

    raw = users.create_session(alice["id"])
    users.delete_session(raw)
    assert users.session_principal(raw) is None

    row, token = users.create_api_token(alice["id"], " laptop ")
    assert token.startswith(TOKEN_PREFIX) and row["name"] == "laptop" and token not in str(row)
    assert users.api_token_principal(token) == {"id": alice["id"], "name": "Alice"}
    assert users.api_token_principal(token[:-1]) is None
    assert users.api_tokens_for(alice["id"])[0]["last_used_at"]
    assert not users.revoke_api_token(alice["id"] + 1, row["id"])
    assert users.revoke_api_token(alice["id"], row["id"])
    assert users.api_token_principal(token) is None


# --------------------------------------------------------------- challenges
def test_challenges_are_single_use_and_expire(users):
    users.put_challenge("abc", "register", "invite:1")
    assert users.pop_challenge("abc", "login") is None  # wrong kind consumes nothing
    assert users.pop_challenge("abc", "register")["subject"] == "invite:1"
    assert users.pop_challenge("abc", "register") is None
    users.put_challenge("old", "login", None, ttl=-1)
    assert users.pop_challenge("old", "login") is None
    users.put_challenge("stale", "login", None, ttl=-1)
    users.put_challenge("fresh", "login", None)
    assert [r["challenge"] for r in users.db.query("SELECT challenge FROM webauthn_challenges")] == ["fresh"]


# --------------------------------------------------------------- principals
def test_v1_me_for_each_credential(client, anon, users):
    op = {"kind": "operator", "name": "operator", "via": "bearer-shared", "user_id": None}
    assert client.get("/v1/me").json() == op
    assert anon.get("/v1/me", cookies={"tally_token": "test-token"}).json()["via"] == "cookie-shared"
    alice = _register(users, "Alice")
    _, token = users.create_api_token(alice["id"], "laptop")
    r = anon.get("/v1/me", headers={"Authorization": f"Bearer {token}"}).json()
    assert r == {"kind": "user", "name": "Alice", "via": "bearer-personal", "user_id": alice["id"]}
    session = users.create_session(alice["id"])
    r = anon.get("/v1/me", cookies={"tally_session": session}).json()
    assert r["via"] == "session" and r["name"] == "Alice"
    # a wrong bearer never falls back to a cookie
    r = anon.get("/v1/me", headers={"Authorization": "Bearer nope"}, cookies={"tally_session": session})
    assert r.status_code == 401
    assert anon.get("/v1/today", cookies={"tally_session": session}).status_code == 200
    assert anon.get("/v1/today", headers={"Authorization": f"Bearer {token}"}).status_code == 200
    assert anon.get("/v1/today", cookies={"tally_session": "stale"}).status_code == 401


def test_operator_only_api(client, anon, users):
    alice = _register(users, "Alice")
    _, token = users.create_api_token(alice["id"], "laptop")
    as_alice = {"Authorization": f"Bearer {token}"}
    r = anon.get("/v1/users", headers=as_alice)
    assert r.status_code == 403 and r.json()["error"]["code"] == "forbidden"
    assert anon.post("/v1/users/invites", json={"name": "Bob"}, headers=as_alice).status_code == 403
    assert anon.get("/v1/users").status_code == 401

    r = client.post("/v1/users/invites", json={"name": "Bob"})
    assert r.status_code == 201
    body = r.json()
    assert body["url"] == f"https://tally.test/invite/{body['token']}" and "warning" not in body
    assert "token_hash" not in body["invite"] and "handle" not in body["invite"]
    assert [i["name"] for i in client.get("/v1/users/invites").json()["invites"]] == ["Bob"]
    assert client.post("/v1/users/invites", json={"name": "Bob"}).status_code == 409
    assert client.post("/v1/users/invites", json={"name": ""}).status_code == 422
    assert client.delete(f"/v1/users/invites/{body['invite']['id']}").json() == {"ok": True}
    assert client.delete(f"/v1/users/invites/{body['invite']['id']}").status_code == 404
    listed = client.get("/v1/users").json()["users"]
    assert [u["name"] for u in listed] == ["Alice"] and "handle" not in listed[0] and listed[0]["tokens"] == 1
    assert client.delete(f"/v1/users/{alice['id']}").json() == {"ok": True}
    assert client.delete(f"/v1/users/{alice['id']}").status_code == 404
    assert client.get("/v1/users").json()["users"] == []
    assert anon.get("/v1/me", headers=as_alice).status_code == 401


def test_invite_warning_without_public_url(app, client):
    app.state.ctx.settings.public_url = ""
    body = client.post("/v1/users/invites", json={"name": "Bob"}).json()
    assert body["url"].startswith("/invite/") and "TALLY_PUBLIC_URL" in body["warning"]


def test_session_cookie_on_the_ui_and_logout(app, users):
    from fastapi.testclient import TestClient

    alice = _register(users, "Alice")
    session = users.create_session(alice["id"])
    c = TestClient(app)
    c.cookies.set("tally_session", session)
    assert c.get("/b/default/", follow_redirects=False).status_code == 200
    assert c.get("/login", follow_redirects=False).status_code == 303  # already signed in
    r = c.post("/logout", follow_redirects=False)
    assert r.status_code == 303 and users.session_principal(session) is None
    assert "tally_session=" in r.headers["set-cookie"]
    c.cookies.set("tally_session", session)  # a replayed cookie is dead too
    assert c.get("/", follow_redirects=False).status_code == 303


def test_shared_cookie_is_secure_under_https(anon):
    r = anon.post("/login", data={"token": "test-token"}, follow_redirects=False)
    assert r.status_code == 303 and "Secure" in r.headers["set-cookie"]


def test_cookie_writes_must_come_from_our_own_pages(app, users):
    """ts.net is a public suffix, so another machine on the tailnet is same-site: SameSite=Lax alone would let a
    form there post with the operator's cookie. Provenance headers decide; bearer requests are exempt."""
    from fastapi.testclient import TestClient

    op = TestClient(app, base_url="https://testserver")
    op.cookies.set("tally_token", "test-token")
    alice = _register(users, "Alice")
    evil = {"Origin": "https://other-box.tailnet.ts.net"}
    same_site = {"Sec-Fetch-Site": "same-site", "Origin": "https://other-box.tailnet.ts.net"}
    ours = {"Origin": "https://testserver", "Sec-Fetch-Site": "same-origin"}
    public = {"Origin": "https://tally.test"}

    for bad in (evil, same_site, {"Referer": "https://other-box.tailnet.ts.net/x"}, {"Origin": "null"}):
        assert op.post(f"/users/{alice['id']}/remove", headers=bad, follow_redirects=False).status_code == 303, bad
        assert op.delete(f"/v1/users/{alice['id']}", headers=bad).status_code == 401, bad
        assert op.post("/v1/users/invites", json={"name": "Eve"}, headers=bad).status_code == 401, bad
        # connecting a feed is a cookie write too: a pasted credential from elsewhere never reaches the service
        connect = {"kind": "strike", "api_key": "sk-x"}
        assert op.post("/connectors", data=connect, headers=bad, follow_redirects=False).status_code == 303, bad
        assert op.delete("/v1/connectors/manual", headers=bad).status_code == 401, bad
    assert users.get_user(alice["id"]) and users.list_invites() == []
    assert "strike" not in {c["id"] for c in app.state.ctx.sync.list_connectors()}
    assert op.get("/users", headers=evil).status_code == 200  # reads are not writes

    assert op.post("/v1/users/invites", json={"name": "Eve"}, headers=ours).status_code == 201
    assert op.post("/v1/users/invites", json={"name": "Fay"}, headers=public).status_code == 201
    assert (
        op.post("/v1/users/invites", json={"name": "Gus"}, headers={"Referer": "https://testserver/users"}).status_code
        == 201
    )
    assert op.post("/v1/users/invites", json={"name": "Hal"}).status_code == 201  # no browser headers: not a browser

    bearer = TestClient(app, headers={"Authorization": "Bearer test-token", **evil})
    assert bearer.post("/v1/users/invites", json={"name": "Ivy"}).status_code == 201

    # a passkey session is a cookie too
    me = TestClient(app, base_url="https://testserver")
    me.cookies.set("tally_session", users.create_session(alice["id"]))
    assert me.post("/settings/tokens", data={"name": "x"}, headers=evil, follow_redirects=False).status_code == 303
    assert users.api_tokens_for(alice["id"]) == []
    assert me.post("/settings/tokens", data={"name": "x"}, headers=ours).status_code == 200
    assert len(users.api_tokens_for(alice["id"])) == 1
