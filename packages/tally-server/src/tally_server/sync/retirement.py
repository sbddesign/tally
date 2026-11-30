"""Recoverable feed disconnection; retain identity, never credentials or financial balances."""

from __future__ import annotations

import hashlib
import json

from ..errors import ApiError


def check_reconnect(sync, connector_id, kind):
    row = sync.db.one("SELECT * FROM feed_retirements WHERE connector_id=?", (connector_id,))
    if row and row["status"] != "disconnected":
        raise ApiError("conflict", "Finish disconnecting this feed on Feeds before reconnecting it.", 409)
    if row and row["kind"] != kind:
        raise ApiError("conflict", f"This feed identity belongs to {row['kind']}; reconnect the same kind.", 409)


def ensure_active(sync, connector_id):
    if sync.db.one("SELECT 1 FROM feed_retirements WHERE connector_id=?", (connector_id,)):
        raise ApiError("conflict", "This feed is disconnected or awaiting cleanup. Return to Feeds.", 409)


def preview(sync, connector_id):
    from .service import MANUAL_ID

    if connector_id == MANUAL_ID:
        raise ApiError("conflict", "the built-in manual-accounts feed cannot be removed", 409)
    retired = sync.db.one("SELECT * FROM feed_retirements WHERE connector_id=?", (connector_id,))
    if retired:
        impact = json.loads(retired["impact_json"])
        impact["status"] = retired["status"]
    else:
        conn = sync.db.one("SELECT * FROM connectors WHERE id=?", (connector_id,))
        if not conn:
            raise ApiError("not_found", f"no connector {connector_id!r}", 404)
        books = {b["id"]: b["name"] for b in sync.ctx.books.list()} if sync.ctx.books else {}
        accounts = {}
        for link in sync.links(connector_id):
            book = link.get("book_id") or link.get("written_book_id")
            account = link.get("ledger_account") or link.get("written_account")
            if book and account:
                accounts[(book, account, link["external_id"])] = {
                    "book_id": book,
                    "book_name": books.get(book, book),
                    "account": account,
                    "external_id": link["external_id"],
                    "needs_reconciliation": link["needs_reconciliation"],
                }
        for row in sync.db.query("SELECT * FROM account_destinations WHERE connector_id=?", (connector_id,)):
            key = (row["book_id"], row["ledger_account"], row["external_id"])
            accounts.setdefault(
                key,
                {
                    "book_id": row["book_id"],
                    "book_name": books.get(row["book_id"], row["book_id"]),
                    "account": row["ledger_account"],
                    "external_id": row["external_id"],
                    "needs_reconciliation": False,
                },
            )
        impact = {
            "id": connector_id,
            "kind": conn["kind"],
            "name": conn["display_name"],
            # Kept so a reconnect under the same id cannot switch a feed between test and live mode.
            "mode": json.loads(conn["config_json"] or "{}").get("mode"),
            "accounts": [accounts[key] for key in sorted(accounts)],
            "status": "connected",
        }
        # A completed refresh or assignment change invalidates an earlier confirmation.
        impact["revision"] = {
            "created_at": conn["created_at"],
            "links": sync.db.query(
                "SELECT * FROM account_links WHERE connector_id=? ORDER BY external_id", (connector_id,)
            ),
            "last_run": sync.db.one("SELECT MAX(id) AS id FROM sync_runs WHERE connector_id=?", (connector_id,)),
        }
    impact["token"] = hashlib.sha256(json.dumps(impact, sort_keys=True).encode()).hexdigest()
    return impact


def list_retired(sync):
    out = []
    for row in sync.db.query("SELECT * FROM feed_retirements ORDER BY started_at DESC, connector_id"):
        impact = json.loads(row.pop("impact_json"))
        row["accounts"] = impact["accounts"]
        row["runs"] = sync.list_runs(5, row["connector_id"])
        out.append(row)
    return out
