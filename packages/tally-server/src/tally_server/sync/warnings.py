"""Retained feed caveats. Reviewing a caveat changes metadata, never the journal."""

from __future__ import annotations

import hashlib
import json

from ..errors import ApiError


def _hash(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _view(group: dict) -> dict:
    items = group["items"]
    reviewed = set(group.get("reviewed_items", []))
    dates = sorted(item["date"] for item in items if item["date"])
    return {
        **group,
        "count": len(items),
        "unreviewed_count": sum(item["key"] not in reviewed for item in items),
        "date_start": dates[0] if dates else None,
        "date_end": dates[-1] if dates else None,
        "undated_count": sum(not item["date"] for item in items),
        "fingerprint": _hash(items),
        "reviewed": bool(items) and all(item["key"] in reviewed for item in items),
    }


def reconcile(db, connector_id: str, run_id: int, warnings, links: dict, *, retain: bool) -> list[dict]:
    """Only complete, non-preview fetches may retire prior warning members."""
    current = {}
    for warning in warnings:
        link = links.get(warning.external_account_id, {})
        book_id = link.get("book_id") if link.get("status") == "mapped" else None
        key = _hash([warning.code, warning.external_account_id, book_id])
        group = current.setdefault(
            key,
            {
                "group_key": key,
                "code": warning.code,
                "title": warning.title,
                "docs_url": warning.docs_url
                if warning.docs_url and warning.docs_url.startswith("https://docs.strike.me/api/")
                else None,
                "message": warning.message,
                "external_account_id": warning.external_account_id,
                "book_id": book_id,
                "items": [],
                "reviewed_items": [],
                "new_count": 0,
                "resolved_count": 0,
            },
        )
        item = {
            "id": warning.item_id,
            "date": warning.date.isoformat() if warning.date else None,
            "message": warning.message,
        }
        item["key"] = _hash([item["id"], item["date"]])
        if not any(existing["key"] == item["key"] for existing in group["items"]):
            group["items"].append(item)
    with db.transaction():
        previous = {
            r["group_key"]: json.loads(r["state_json"])
            for r in db.query(
                "SELECT group_key, state_json FROM feed_warning_reviews WHERE connector_id=?", (connector_id,)
            )
        }
        # A preview can display what it found, but cannot claim anything was resolved.
        keys = current.keys() | previous.keys() if retain else current.keys()
        result = []
        for key in sorted(keys):
            old = previous.get(key, {})
            group = current.get(key) or {**old, "items": []}
            group["items"].sort(key=lambda item: item["key"])
            before = {item["key"] for item in old.get("items", [])}
            now = {item["key"] for item in group["items"]}
            group["reviewed_items"] = sorted(set(old.get("reviewed_items", [])) & before & now)
            group["new_count"] = len(now - before)
            group["resolved_count"] = len(before - now) if retain else 0
            group["run_id"] = run_id
            group["reviewable"] = retain
            if retain:
                db.execute(
                    "INSERT INTO feed_warning_reviews(connector_id,group_key,state_json) VALUES(?,?,?) "
                    "ON CONFLICT(connector_id,group_key) DO UPDATE SET state_json=excluded.state_json",
                    (connector_id, key, json.dumps(group)),
                )
            if now or group["resolved_count"]:
                result.append(_view(group))
        return result


def reviewed_ids(db, connector_id: str, code: str) -> frozenset[str]:
    """Item IDs a person marked reviewed in this connector's current `code` warning groups."""
    ids = set()
    for row in db.query("SELECT state_json FROM feed_warning_reviews WHERE connector_id=?", (connector_id,)):
        group = json.loads(row["state_json"])
        if group.get("code") == code:
            reviewed = set(group.get("reviewed_items", []))
            ids.update(item["id"] for item in group.get("items", []) if item["key"] in reviewed)
    return frozenset(ids)


def has_unreviewed(db, connector_id: str, code: str, external_account_id: str) -> bool:
    """Whether this account has a `code` warning nobody has marked reviewed."""
    for row in db.query("SELECT state_json FROM feed_warning_reviews WHERE connector_id=?", (connector_id,)):
        group = json.loads(row["state_json"])
        if group.get("code") == code and group.get("external_account_id") == external_account_id:
            reviewed = set(group.get("reviewed_items", []))
            if any(item["key"] not in reviewed for item in group.get("items", [])):
                return True
    return False


def unreviewed_counts(db, codes: tuple[str, ...]) -> dict[tuple[str, str], int]:
    """(connector, external account) -> how many `codes` warnings nobody has marked reviewed."""
    counts: dict[tuple[str, str], int] = {}
    for row in db.query("SELECT connector_id, state_json FROM feed_warning_reviews"):
        group = json.loads(row["state_json"])
        if group.get("code") in codes:
            reviewed = set(group.get("reviewed_items", []))
            count = sum(item["key"] not in reviewed for item in group.get("items", []))
            if count:
                key = (row["connector_id"], group.get("external_account_id"))
                counts[key] = counts.get(key, 0) + count
    return counts


def overlay(db, run: dict) -> dict:
    """Keep historical membership; reflect later reviews of the identical current group."""
    groups = []
    for original in run.get("warning_groups", []):
        group = dict(original)
        row = db.one(
            "SELECT state_json FROM feed_warning_reviews WHERE connector_id=? AND group_key=?",
            (run["connector_id"], group["group_key"]),
        )
        current = _view(json.loads(row["state_json"])) if row else None
        if current and current["fingerprint"] == group["fingerprint"] and group.get("reviewable"):
            group["reviewed_items"] = current["reviewed_items"]
            group["reviewable"] = current["run_id"] == run["id"]
        else:
            group["reviewable"] = False
        groups.append(_view(group))
    run["warning_groups"] = groups
    run["warnings"] = [*run["warnings"], *summaries(groups)]
    return run


def summaries(groups: list[dict]) -> list[str]:
    return [f"{g['unreviewed_count']} item(s): {g['message']}" for g in groups if g["unreviewed_count"]]


def review(db, connector_id: str, run: dict, group_key: str, fingerprint: str, allowed: set[str] | None) -> None:
    with db.transaction():
        group = next((g for g in run["warning_groups"] if g["group_key"] == group_key), None)
        if not group or (allowed is not None and group["book_id"] not in allowed):
            raise ApiError("not_found", "Warning group not found in the permitted books.", 404)
        row = db.one(
            "SELECT state_json FROM feed_warning_reviews WHERE connector_id=? AND group_key=?",
            (connector_id, group_key),
        )
        current = _view(json.loads(row["state_json"])) if row else None
        if (
            not group.get("reviewable")
            or not current
            or not current["items"]
            or group["fingerprint"] != fingerprint
            or current["fingerprint"] != fingerprint
        ):
            raise ApiError("conflict", "Warnings changed. Read the latest sync run before marking them reviewed.", 409)
        current["reviewed_items"] = [item["key"] for item in current["items"]]
        db.execute(
            "UPDATE feed_warning_reviews SET state_json=? WHERE connector_id=? AND group_key=?",
            (json.dumps(current), connector_id, group_key),
        )
