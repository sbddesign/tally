"""Individually revocable, accounting-only agent credentials. NULL owner denotes the operator."""

from __future__ import annotations

import json
import secrets

from .errors import ApiError
from .users import _clean_name, _hash, _in, _now

PREFIX = "tally_agent_"


class AgentService:
    def __init__(self, db):
        self.db = db

    @staticmethod
    def _scope_json(book_ids: list[str] | None) -> str | None:
        if book_ids is None:
            return None
        cleaned = sorted({b.strip() for b in book_ids if isinstance(b, str) and b.strip()})
        if not cleaned:
            raise ApiError("validation", "select at least one book, or allow all books", 422)
        return json.dumps(cleaned, separators=(",", ":"))

    @staticmethod
    def scope_ids(row) -> list[str] | None:
        raw = row.get("book_scope_json") if isinstance(row, dict) else row["book_scope_json"]
        return None if not raw else list(json.loads(raw))

    @staticmethod
    def scope_label(row) -> str:
        ids = AgentService.scope_ids(row)
        return "all books" if ids is None else ", ".join(ids)

    def list(self, actor):
        clause, params = ("", ()) if actor.is_operator else ("WHERE a.owner_user_id=?", (actor.user_id,))
        rows = self.db.query(
            "SELECT a.id,a.name,a.owner_user_id,a.created_at,a.last_used_at,COALESCE(u.name,'Operator') AS owner_name,"
            "a.book_scope_json "
            f"FROM agent_connections a LEFT JOIN users u ON u.id=a.owner_user_id {clause} ORDER BY a.id DESC",
            params,
        )
        for row in rows:
            row["book_scope"] = self.scope_ids(row)
            row["book_scope_label"] = self.scope_label(row)
        return rows

    def create(self, actor, name, book_ids: list[str] | None = None):
        raw = PREFIX + secrets.token_urlsafe(32)
        cur = self.db.execute(
            "INSERT INTO agent_connections(owner_user_id,name,token_hash,book_scope_json,created_at) VALUES(?,?,?,?,?)",
            (None if actor.is_operator else actor.user_id, _clean_name(name), _hash(raw), self._scope_json(book_ids), _now()),
        )
        return next(row for row in self.list(actor) if row["id"] == cur.lastrowid), raw

    def revoke(self, actor, agent_id):
        clause, params = ("", ()) if actor.is_operator else (" AND owner_user_id=?", (actor.user_id,))
        if not self.db.execute("DELETE FROM agent_connections WHERE id=?" + clause, (agent_id, *params)).rowcount:
            raise ApiError("not_found", "no such agent connection", 404)

    def resolve(self, token):
        if not token.startswith(PREFIX):
            return None
        row = self.db.one(
            "SELECT id,name,owner_user_id,last_used_at,book_scope_json FROM agent_connections WHERE token_hash=?",
            (_hash(token),),
        )
        if row and (not row["last_used_at"] or row["last_used_at"] < _in(-60)):
            self.db.execute("UPDATE agent_connections SET last_used_at=? WHERE id=?", (_now(), row["id"]))
        return row
