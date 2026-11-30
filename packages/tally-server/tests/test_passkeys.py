"""The WebAuthn ceremonies, driven by the software authenticator with no HTTP in between."""

import pytest
from softauth import InvalidStateError, SoftAuthenticator
from tally_server import passkeys
from tally_server.errors import ApiError
from webauthn.helpers import bytes_to_base64url

ORIGIN = "https://tally.test"


@pytest.fixture
def c(app):
    return app.state.ctx


def _enrol(c, name: str, auth: SoftAuthenticator, label: str = "Mac") -> dict:
    """Invite → registration ceremony → user + passkey rows, the way the HTTP layer will do it."""
    invite, _ = c.users.create_invite(name)
    subject = passkeys.invite_subject(invite)
    opts = passkeys.registration_options(c, user_name=name, handle=invite["handle"], subject=subject)
    cred = auth.create(opts, ORIGIN)
    v = passkeys.verify_registration(c, cred, subject=subject)
    with c.users.db.transaction():
        user = c.users.accept_invite(invite)
        c.users.add_passkey(
            user["id"],
            credential_id=cred["id"],
            public_key=v.credential_public_key,
            sign_count=v.sign_count,
            name=label,
            transports=passkeys.transports_of(cred),
            backed_up=v.credential_backed_up,
        )
    return user


def test_registration_options_shape(c):
    invite, _ = c.users.create_invite("Alice")
    opts = passkeys.registration_options(c, user_name="Alice", handle=invite["handle"], subject="invite:1")
    assert opts["rp"] == {"name": "tally", "id": "tally.test"}
    assert opts["user"]["name"] == "Alice" and opts["user"]["id"] == bytes_to_base64url(invite["handle"])
    assert opts["authenticatorSelection"]["residentKey"] == "required"
    assert opts["authenticatorSelection"]["userVerification"] == "preferred"
    assert opts["attestation"] == "none" and {p["alg"] for p in opts["pubKeyCredParams"]} >= {-7, -8, -257}
    assert c.users.db.one("SELECT * FROM webauthn_challenges")["subject"] == "invite:1"
    opts = passkeys.registration_options(
        c, user_name="Alice", handle=invite["handle"], subject="invite:1", exclude_ids=["AQID"]
    )
    assert opts["excludeCredentials"] == [{"type": "public-key", "id": "AQID"}]


def test_register_then_sign_in(c):
    auth = SoftAuthenticator()
    alice = _enrol(c, "Alice", auth)
    stored = c.users.passkey_by_credential_id(auth.id)
    assert stored["user_id"] == alice["id"] and stored["sign_count"] == 0 and stored["transports"] == '["internal"]'
    assert c.users.invite_by_token("x")[1] == "unknown" and c.users.list_invites() == []

    opts = passkeys.authentication_options(c)
    assert opts["rpId"] == "tally.test" and not opts.get("allowCredentials")
    assert opts["userVerification"] == "preferred"
    row = passkeys.verify_authentication(c, auth.get(opts, ORIGIN))
    assert row["user_name"] == "Alice" and row["user_id"] == alice["id"]
    after = c.users.passkey_by_credential_id(auth.id)
    assert after["sign_count"] == 1 and after["last_used_at"]
    assert c.users.get_user(alice["id"])["last_seen_at"]


def test_challenges_are_single_use_and_bound_to_their_subject(c):
    auth = SoftAuthenticator()
    invite, _ = c.users.create_invite("Alice")
    subject = passkeys.invite_subject(invite)
    opts = passkeys.registration_options(c, user_name="Alice", handle=invite["handle"], subject=subject)
    cred = auth.create(opts, ORIGIN)
    with pytest.raises(ApiError) as e:
        passkeys.verify_registration(c, cred, subject="invite:999")  # someone else's invite
    assert e.value.code == "passkey_rejected" and "different" in e.value.message
    with pytest.raises(ApiError) as e:
        passkeys.verify_registration(c, cred, subject=subject)  # the challenge was consumed above
    assert "expired" in e.value.message
    with pytest.raises(ApiError):
        passkeys.verify_registration(c, {"response": {}}, subject=subject)
    with pytest.raises(ApiError):
        passkeys.verify_registration(c, "garbage", subject=subject)


def test_wrong_origin_is_rejected(c):
    auth = SoftAuthenticator()
    invite, _ = c.users.create_invite("Alice")
    subject = passkeys.invite_subject(invite)
    opts = passkeys.registration_options(c, user_name="Alice", handle=invite["handle"], subject=subject)
    with pytest.raises(ApiError) as e:
        passkeys.verify_registration(c, auth.create(opts, "http://100.1.2.3:8420"), subject=subject)
    assert e.value.status == 400 and "origin" in e.value.message.lower()

    _enrol(c, "Bob", auth)
    opts = passkeys.authentication_options(c)
    with pytest.raises(ApiError) as e:
        passkeys.verify_authentication(c, auth.get(opts, "https://evil.test"))
    assert e.value.status == 401


def test_unknown_passkey_and_wrong_key(c):
    stranger = SoftAuthenticator()
    stranger.user_handle = b"\x00" * 32
    opts = passkeys.authentication_options(c)
    with pytest.raises(ApiError) as e:
        passkeys.verify_authentication(c, stranger.get(opts, ORIGIN))
    assert e.value.code == "unknown_passkey" and e.value.status == 401

    real = SoftAuthenticator()
    _enrol(c, "Alice", real)
    forged = SoftAuthenticator()
    forged.credential_id, forged.user_handle = real.credential_id, real.user_handle  # right id, wrong private key
    opts = passkeys.authentication_options(c)
    with pytest.raises(ApiError) as e:
        passkeys.verify_authentication(c, forged.get(opts, ORIGIN))
    assert e.value.code == "passkey_rejected" and e.value.status == 401

    # a valid signature carrying another account's handle is refused too
    swapped = auth_with_handle(real, b"\x01" * 32)
    opts = passkeys.authentication_options(c)
    with pytest.raises(ApiError) as e:
        passkeys.verify_authentication(c, swapped.get(opts, ORIGIN))
    assert "different account" in e.value.message


def auth_with_handle(auth: SoftAuthenticator, handle: bytes) -> SoftAuthenticator:
    other = SoftAuthenticator()
    other.key, other.credential_id, other.sign_count, other.user_handle = auth.key, auth.credential_id, 50, handle
    return other


def test_sign_count_regression_is_refused_and_zero_counters_are_fine(c):
    auth = SoftAuthenticator()
    _enrol(c, "Alice", auth)
    passkeys.verify_authentication(c, auth.get(passkeys.authentication_options(c), ORIGIN))
    passkeys.verify_authentication(c, auth.get(passkeys.authentication_options(c), ORIGIN))
    assert c.users.passkey_by_credential_id(auth.id)["sign_count"] == 2
    with pytest.raises(ApiError) as e:  # a cloned authenticator replaying an old counter
        passkeys.verify_authentication(c, auth.get(passkeys.authentication_options(c), ORIGIN, sign_count=1))
    assert e.value.status == 401 and c.users.passkey_by_credential_id(auth.id)["sign_count"] == 2

    synced = SoftAuthenticator(counter=False, backed_up=True, uv=True)
    _enrol(c, "Bob", synced, label="iPhone")
    assert c.users.passkey_by_credential_id(synced.id)["backed_up"] == 1
    for _ in range(2):  # 0 → 0 is what iCloud/Google passkeys report
        row = passkeys.verify_authentication(c, synced.get(passkeys.authentication_options(c), ORIGIN))
    assert row["user_name"] == "Bob" and c.users.passkey_by_credential_id(synced.id)["sign_count"] == 0


def test_second_passkey_uses_exclude_list(c):
    first = SoftAuthenticator()
    alice = _enrol(c, "Alice", first)
    exclude = [p["credential_id"] for p in c.users.passkeys_for(alice["id"])]
    subject = passkeys.user_subject(alice["id"])
    opts = passkeys.registration_options(
        c, user_name="Alice", handle=alice["handle"], subject=subject, exclude_ids=exclude
    )
    with pytest.raises(InvalidStateError):
        first.create(opts, ORIGIN)  # the browser refuses to re-register the same authenticator
    second = SoftAuthenticator()
    cred = second.create(opts, ORIGIN)
    v = passkeys.verify_registration(c, cred, subject=subject)
    c.users.add_passkey(
        alice["id"], credential_id=cred["id"], public_key=v.credential_public_key, sign_count=0, name="Key"
    )
    assert len(c.users.passkeys_for(alice["id"])) == 2
    assert (
        passkeys.verify_authentication(c, second.get(passkeys.authentication_options(c), ORIGIN))["user_id"]
        == alice["id"]
    )


def test_disabled_without_public_url(c):
    c.settings.public_url = ""
    for call in (
        lambda: passkeys.registration_options(c, user_name="a", handle=b"x" * 32, subject="invite:1"),
        lambda: passkeys.authentication_options(c),
        lambda: passkeys.verify_registration(c, {}, subject="invite:1"),
        lambda: passkeys.verify_authentication(c, {}),
    ):
        with pytest.raises(ApiError) as e:
            call()
        assert e.value.code == "passkeys_unavailable" and e.value.status == 409
