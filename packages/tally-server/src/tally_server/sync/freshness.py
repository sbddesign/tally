"""Per-account source-date health, separate from refresh and journal reconciliation."""

from __future__ import annotations

import datetime as dt


def state(
    kind: str,
    balance_date: str | None,
    max_balance_date: str | None,
    today: dt.date,
    stale_days: dict[str, int],
    balance_date_reported: bool | None = None,
) -> str | None:
    """Return source-date health for live feeds; undated/manual sources have no clock."""
    if kind in {"manual", "filedrop"} or not balance_date:
        return None
    if balance_date_reported is False:
        return "no_source_date"
    reported = dt.date.fromisoformat(balance_date)
    if max_balance_date and reported < dt.date.fromisoformat(max_balance_date):
        return "regressed"
    limit = stale_days.get(kind, 7)
    return "stale" if (today - reported).days > limit else "fresh"


# Peers have announced this many blocks the node has not applied: about an hour of chain, on any network.
HEADERS_BEHIND_BLOCKS = 6


def chain_lag(tip: dict | None, max_age_hours: int) -> dict | None:
    """Was a Bitcoin node keeping up when it answered its last refresh? None when the feed reports no chain tip.

    Judged at the refresh, not now, so a feed nobody refreshed stays the feed-age check's finding alone. Block age is
    only measured on mainnet: test networks can pause for hours, and regtest has blocks only on request.
    """
    if not tip:
        return None
    blocks_behind = max(0, tip["headers"] - tip["height"])
    age = None
    if tip.get("block_time"):
        # A miner's timestamp can run ahead of this clock; that is not a negative age.
        elapsed = dt.datetime.fromisoformat(tip["checked_at"]) - dt.datetime.fromisoformat(tip["block_time"])
        age = max(elapsed, dt.timedelta(0))
    measured = tip["chain"] == "main"
    peers_ahead = blocks_behind >= HEADERS_BEHIND_BLOCKS
    if peers_ahead or (measured and age is not None and age > dt.timedelta(hours=max_age_hours)):
        lag_state = "behind"
    elif measured and age is None:
        lag_state = "unknown"
    else:
        lag_state = "current"
    return {
        "state": lag_state,
        "peers_ahead": peers_ahead,
        "blocks_behind": blocks_behind,
        "tip_age": None if age is None else _spoken_age(age),
    }


def node_lag_text(lag: dict) -> str:
    """What a node reported at its last refresh, in the words the UI and the refresh report share."""
    if lag["peers_ahead"]:
        return f"the node was {lag['blocks_behind']} blocks behind its peers"
    return f"the node's newest block was {lag['tip_age']} old"


def _spoken_age(age: dt.timedelta) -> str:
    minutes = int(age.total_seconds() // 60)
    if minutes < 120:
        return f"{minutes} minute{'' if minutes == 1 else 's'}"
    if minutes < 48 * 60:
        return f"{minutes // 60} hours"
    return f"{minutes // (24 * 60)} days"
