"""The user directory: invited people, their passkeys, browser sessions and personal API tokens.

Whoever holds the shared API key (the "operator") invites a person by name and gets a one-time link. Opening the
link creates a passkey; from then on that person signs in with it, and can mint personal API tokens for the agent.

Every secret handed out (invite token, session id, personal token) is random and stored only as a sha256 hash, so a
copy of tally.db is not a set of credentials. This is the one part of the database that cannot be rebuilt from the
journal; back it up with the rest of /data. No WebAuthn here: this module only stores what `passkeys.py` verifies.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import secrets

from .db import Database
from .errors import ApiError
from .settings import Settings

INVITE_DAYS = 7
SESSION_DAYS = 90
CHALLENGE_TTL = 300  # seconds a browser has to finish a ceremony
TOKEN_PREFIX = "tally_"  # personal tokens are recognisable in ~/.config/tally/env; the shared key has no prefix
NAME_MAX = 64
_TOUCH_EVERY = 60  # seconds between last_seen_at updates for one session


def _now() -> str:
    return dt.datetime.now(dt.UTC).isoformat(timespec="seconds")


def _in(seconds: float) -> str:
    return (dt.datetime.now(dt.UTC) + dt.timedelta(seconds=seconds)).isoformat(timespec="seconds")


def _hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _clean_name(name: str) -> str:
    name = " ".join((name or "").split())
    if not name:
        raise ApiError("validation", "a name is required", 422)
    if len(name) > NAME_MAX:
        raise ApiError("validation", f"names are at most {NAME_MAX} characters", 422)
    return name


class UserService:
    def __init__(self, db: Database, settings: Settings):
        self.db = db
        self.settings = settings

    # ------------------------------------------------------------- users
    def list_users(self) -> list[dict]:
        return self.db.query(
            "SELECT u.*,"
            " (SELECT COUNT(*) FROM passkeys p WHERE p.user_id = u.id) AS passkeys,"
            " (SELECT COUNT(*) FROM api_tokens t WHERE t.user_id = u.id) AS tokens"
            " FROM users u ORDER BY u.name COLLATE NOCASE"
        )

    def get_user(self, user_id: int) -> dict | None:
        return self.db.one("SELECT * FROM users WHERE id = ?", (user_id,))

    def user_by_name(self, name: str) -> dict | None:
        return self.db.one("SELECT * FROM users WHERE name = ? COLLATE NOCASE", (name.strip(),))

    def remove_user(self, user_id: int) -> bool:
        """Delete a person; their passkeys, sessions and tokens go with them (ON DELETE CASCADE)."""
        return self.db.execute("DELETE FROM users WHERE id = ?", (user_id,)).rowcount > 0

    def touch_user(self, user_id: int) -> None:
        self.db.execute("UPDATE users SET last_seen_at = ? WHERE id = ?", (_now(), user_id))

    # ----------------------------------------------------------- invites
    def create_invite(self, name: str, days: int = INVITE_DAYS) -> tuple[dict, str]:
        """Issue a one-time invite for `name`. Returns the row and the raw URL token (never stored)."""
        name = _clean_name(name)
        if self.user_by_name(name):
            raise ApiError("conflict", f"{name!r} is already a user", 409)
        if any(i["name"].lower() == name.lower() for i in self.list_invites()):
            raise ApiError("conflict", f"{name!r} already has a pending invite; revoke it first", 409)
        raw = secrets.token_urlsafe(32)
        cur = self.db.execute(
            "INSERT INTO invites (token_hash, name, handle, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
            (_hash(raw), name, secrets.token_bytes(32), _now(), _in(days * 86400)),
        )
        return self.get_invite(cur.lastrowid), raw

    def get_invite(self, invite_id: int) -> dict | None:
        return self.db.one("SELECT * FROM invites WHERE id = ?", (invite_id,))

    def invite_by_token(self, raw: str) -> tuple[dict | None, str]:
        """Look an invite up by its URL token. The reason is one of ok | unknown | used | revoked | expired."""
        row = self.db.one("SELECT * FROM invites WHERE token_hash = ?", (_hash(raw or ""),))
        if row is None:
            return None, "unknown"
        return row, self._invite_state(row)

    @staticmethod
    def _invite_state(row: dict) -> str:
        if row["revoked_at"]:
            return "revoked"
        if row["used_at"]:
            return "used"
        if row["expires_at"] < _now():
            return "expired"
        return "ok"

    def list_invites(self, pending_only: bool = True) -> list[dict]:
        rows = self.db.query("SELECT * FROM invites ORDER BY created_at DESC")
        if pending_only:
            rows = [r for r in rows if self._invite_state(r) == "ok"]
        return rows

    def revoke_invite(self, invite_id: int) -> bool:
        cur = self.db.execute(
            "UPDATE invites SET revoked_at = ? WHERE id = ? AND used_at IS NULL AND revoked_at IS NULL",
            (_now(), invite_id),
        )
        return cur.rowcount > 0

    def invite_url(self, raw: str) -> str:
        """Absolute when TALLY_PUBLIC_URL is set; otherwise a path the operator has to prefix themselves."""
        return f"{self.settings.public_url}/invite/{raw}"

    def accept_invite(self, invite: dict) -> dict:
        """Claim an invite and create the person it was for. Call inside `db.transaction()` together with
        `add_passkey`, so a rejected credential leaves no half-made user behind. The claim is conditional: an invite
        revoked, used or expired since it was last read (e.g. while the browser was busy with Touch ID) is refused."""
        now = _now()
        claimed = self.db.execute(
            "UPDATE invites SET used_at = ? WHERE id = ? AND used_at IS NULL AND revoked_at IS NULL AND expires_at > ?",
            (now, invite["id"], now),
        )
        if claimed.rowcount == 0:
            raise ApiError("invite_gone", "this invite was used, cancelled or expired in the meantime", 410)
        cur = self.db.execute(
            "INSERT INTO users (name, handle, created_at, last_seen_at) VALUES (?, ?, ?, ?)",
            (invite["name"], invite["handle"], now, now),
        )
        self.db.execute("UPDATE invites SET user_id = ? WHERE id = ?", (cur.lastrowid, invite["id"]))
        return self.get_user(cur.lastrowid)

    # ---------------------------------------------------------- passkeys
    def add_passkey(
        self,
        user_id: int,
        *,
        credential_id: str,
        public_key: bytes,
        sign_count: int,
        name: str,
        transports: list[str] | None = None,
        backed_up: bool = False,
    ) -> dict:
        if self.db.one("SELECT 1 FROM passkeys WHERE credential_id = ?", (credential_id,)):
            raise ApiError("conflict", "this passkey is already registered", 409)
        cur = self.db.execute(
            "INSERT INTO passkeys (user_id, credential_id, public_key, sign_count, transports, backed_up, name,"
            " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (
                user_id,
                credential_id,
                public_key,
                sign_count,
                json.dumps(transports) if transports else None,
                int(backed_up),
                _clean_name(name) if name and name.strip() else "Passkey",
                _now(),
            ),
        )
        return self.db.one("SELECT * FROM passkeys WHERE id = ?", (cur.lastrowid,))

    def passkeys_for(self, user_id: int) -> list[dict]:
        return self.db.query("SELECT * FROM passkeys WHERE user_id = ? ORDER BY created_at, id", (user_id,))

    def passkey_by_credential_id(self, credential_id: str) -> dict | None:
        """The passkey plus its owner's name and handle, for the login ceremony."""
        return self.db.one(
            "SELECT p.*, u.name AS user_name, u.handle AS user_handle FROM passkeys p JOIN users u ON u.id = p.user_id"
            " WHERE p.credential_id = ?",
            (credential_id,),
        )

    def touch_passkey(self, passkey_id: int, sign_count: int) -> None:
        self.db.execute(
            "UPDATE passkeys SET sign_count = ?, last_used_at = ? WHERE id = ?", (sign_count, _now(), passkey_id)
        )

    def rename_passkey(self, user_id: int, passkey_id: int, name: str) -> bool:
        cur = self.db.execute(
            "UPDATE passkeys SET name = ? WHERE id = ? AND user_id = ?", (_clean_name(name), passkey_id, user_id)
        )
        return cur.rowcount > 0

    def remove_passkey(self, user_id: int, passkey_id: int) -> bool:
        """A person may not delete their last passkey: it would lock them out with no way back in but a new invite."""
        with self.db.transaction():
            mine = self.passkeys_for(user_id)
            if not any(p["id"] == passkey_id for p in mine):
                return False
            if len(mine) <= 1:
                raise ApiError("last_passkey", "this is your only passkey; add another one first", 409)
            self.db.execute("DELETE FROM passkeys WHERE id = ? AND user_id = ?", (passkey_id, user_id))
        return True

    # ---------------------------------------------------------- sessions
    def create_session(self, user_id: int) -> str:
        raw = secrets.token_urlsafe(32)
        self.db.execute(
            "INSERT INTO sessions (id_hash, user_id, created_at, expires_at, last_seen_at) VALUES (?, ?, ?, ?, ?)",
            (_hash(raw), user_id, _now(), _in(SESSION_DAYS * 86400), _now()),
        )
        return raw

    def session_principal(self, raw: str) -> dict | None:
        """The user a session cookie belongs to (id, name), or None when unknown or expired."""
        row = self.db.one(
            "SELECT s.id_hash, s.expires_at, s.last_seen_at, u.id, u.name FROM sessions s JOIN users u ON u.id = s.user_id"
            " WHERE s.id_hash = ?",
            (_hash(raw or ""),),
        )
        if row is None:
            return None
        now = _now()
        if row["expires_at"] < now:
            self.db.execute("DELETE FROM sessions WHERE id_hash = ?", (row["id_hash"],))
            return None
        if not row["last_seen_at"] or row["last_seen_at"] < _in(-_TOUCH_EVERY):
            self.db.execute("UPDATE sessions SET last_seen_at = ? WHERE id_hash = ?", (now, row["id_hash"]))
            self.touch_user(row["id"])
        return {"id": row["id"], "name": row["name"]}

    def delete_session(self, raw: str) -> None:
        self.db.execute("DELETE FROM sessions WHERE id_hash = ?", (_hash(raw or ""),))

    def delete_sessions_for(self, user_id: int) -> None:
        self.db.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))

    # ---------------------------------------------------- personal tokens
    def create_api_token(self, user_id: int, name: str) -> tuple[dict, str]:
        """Mint a personal bearer token. The raw value is returned once and never stored."""
        raw = TOKEN_PREFIX + secrets.token_urlsafe(32)
        cur = self.db.execute(
            "INSERT INTO api_tokens (token_hash, user_id, name, created_at) VALUES (?, ?, ?, ?)",
            (_hash(raw), user_id, _clean_name(name), _now()),
        )
        return self.db.one("SELECT * FROM api_tokens WHERE id = ?", (cur.lastrowid,)), raw

    def api_token_principal(self, raw: str) -> dict | None:
        row = self.db.one(
            "SELECT t.id AS token_id, t.last_used_at, u.id, u.name FROM api_tokens t JOIN users u ON u.id = t.user_id"
            " WHERE t.token_hash = ?",
            (_hash(raw or ""),),
        )
        if row is None:
            return None
        if not row["last_used_at"] or row["last_used_at"] < _in(-_TOUCH_EVERY):
            self.db.execute("UPDATE api_tokens SET last_used_at = ? WHERE id = ?", (_now(), row["token_id"]))
            self.touch_user(row["id"])
        return {"id": row["id"], "name": row["name"]}

    def revoke_api_token(self, user_id: int, token_id: int) -> bool:
        return self.db.execute("DELETE FROM api_tokens WHERE id = ? AND user_id = ?", (token_id, user_id)).rowcount > 0

    def api_tokens_for(self, user_id: int) -> list[dict]:
        return self.db.query("SELECT * FROM api_tokens WHERE user_id = ? ORDER BY created_at, id", (user_id,))

    # -------------------------------------------------------- challenges
    def put_challenge(self, challenge: str, kind: str, subject: str | None, ttl: int = CHALLENGE_TTL) -> None:
        """Remember a challenge we handed to a browser. Expired ones are swept on every insert."""
        self.db.execute("DELETE FROM webauthn_challenges WHERE expires_at < ?", (_now(),))
        self.db.execute(
            "INSERT OR REPLACE INTO webauthn_challenges (challenge, kind, subject, expires_at) VALUES (?, ?, ?, ?)",
            (challenge, kind, subject, _in(ttl)),
        )

    def pop_challenge(self, challenge: str, kind: str) -> dict | None:
        """Consume a challenge: it is gone after this call whether or not it was still valid."""
        rows = self.db.query(
            "DELETE FROM webauthn_challenges WHERE challenge = ? AND kind = ? RETURNING *", (challenge, kind)
        )
        if not rows or rows[0]["expires_at"] < _now():
            return None
        return rows[0]
