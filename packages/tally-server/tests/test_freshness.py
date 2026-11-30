"""Per-kind feed-age policy and the date regression rule."""

import datetime as dt
import sqlite3

import pytest
from tally_server.db.connection import Database
from tally_server.settings import Settings
from tally_server.sync.freshness import chain_lag, node_lag_text, state


def test_kind_limits_and_undated_sources(monkeypatch):
    monkeypatch.setenv("TALLY_FEED_STALE_DAYS_BITCOIN", "1")
    limits = Settings().feed_stale_days
    assert limits == {"simplefin": 7, "bitcoin": 1, "strike": 2, "stripe": 2, "paypal": 2}
    today = dt.date(2026, 8, 24)
    assert state("simplefin", "2026-08-17", "2026-08-17", today, limits) == "fresh"
    assert state("simplefin", "2026-08-16", "2026-08-16", today, limits) == "stale"
    assert state("bitcoin", "2026-08-22", "2026-08-22", today, limits) == "stale"
    assert state("bitcoin", "2026-08-24", "2026-08-25", today, limits) == "regressed"
    assert state("simplefin", "2026-08-24", None, today, limits, False) == "no_source_date"
    assert state("simplefin", "2026-08-24", None, today, limits, True) == "fresh"
    assert state("filedrop", "2026-08-01", "2026-08-01", today, limits) is None
    assert state("manual", "2026-08-01", "2026-08-01", today, limits) is None
    assert state("stripe", None, None, today, limits) is None


def test_invalid_kind_limit_is_rejected(monkeypatch):
    monkeypatch.setenv("TALLY_FEED_STALE_DAYS_SIMPLEFIN", "0")
    with pytest.raises(ValueError, match="TALLY_FEED_STALE_DAYS_SIMPLEFIN"):
        Settings()


def test_existing_balance_date_becomes_regression_high_water(tmp_path):
    path = tmp_path / "tally.db"
    db = Database(str(path))
    db.execute(
        "INSERT INTO account_state(connector_id, external_id, last_balance_date) VALUES(?,?,?)",
        ("bitcoin", "wallet", "2026-08-24"),
    )
    db.close()
    with sqlite3.connect(path) as legacy:
        legacy.execute("ALTER TABLE account_state DROP COLUMN max_balance_date")
        legacy.execute("ALTER TABLE account_state DROP COLUMN last_balance_date_reported")
    upgraded = Database(str(path))
    row = upgraded.one("SELECT last_balance_date, max_balance_date FROM account_state WHERE external_id='wallet'")
    assert row == {"last_balance_date": "2026-08-24", "max_balance_date": "2026-08-24"}
    upgraded.close()


def test_legacy_simplefin_fallback_date_is_not_assumed_source_reported(tmp_path):
    path = tmp_path / "tally.db"
    db = Database(str(path))
    db.execute(
        "INSERT INTO connectors(id, kind, display_name, created_at) VALUES(?,?,?,?)",
        ("family_bank", "simplefin", "Family bank", "2026-08-24"),
    )
    db.execute(
        "INSERT INTO account_state(connector_id, external_id, last_balance_date) VALUES(?,?,?)",
        ("family_bank", "checking", "2026-08-24"),
    )
    db.close()
    with sqlite3.connect(path) as legacy:
        legacy.execute("ALTER TABLE account_state DROP COLUMN max_balance_date")
        legacy.execute("ALTER TABLE account_state DROP COLUMN last_balance_date_reported")
    upgraded = Database(str(path))
    assert upgraded.one("SELECT max_balance_date FROM account_state WHERE external_id='checking'") == {
        "max_balance_date": None
    }
    assert upgraded.one("SELECT last_balance_date_reported FROM account_state WHERE external_id='checking'") == {
        "last_balance_date_reported": None
    }
    upgraded.close()


def test_intentionally_missing_source_date_stays_without_high_water_after_reopen(tmp_path):
    path = tmp_path / "tally.db"
    db = Database(str(path))
    db.execute(
        "INSERT INTO account_state(connector_id, external_id, last_balance_date, max_balance_date) VALUES(?,?,?,NULL)",
        ("simplefin", "checking", "2026-08-24"),
    )
    db.close()
    reopened = Database(str(path))
    assert reopened.one("SELECT max_balance_date FROM account_state WHERE external_id='checking'") == {
        "max_balance_date": None
    }
    reopened.close()


def test_upgrade_keeps_only_source_dated_balances_as_dated_evidence(tmp_path):
    path = tmp_path / "tally.db"
    db = Database(str(path))
    for external_id, reported in (("dated", 1), ("undated", 0), ("legacy", None)):
        db.execute(
            "INSERT INTO account_state(connector_id, external_id, last_balance, last_balance_date, "
            "last_balance_date_reported) VALUES(?,?,?,?,?)",
            ("feed", external_id, "10.00", "2026-08-24", reported),
        )
    db.close()
    with sqlite3.connect(path) as legacy:
        legacy.execute("ALTER TABLE account_state DROP COLUMN dated_balance")
        legacy.execute("ALTER TABLE account_state DROP COLUMN dated_balance_date")
    upgraded = Database(str(path))
    rows = upgraded.query("SELECT external_id, dated_balance, dated_balance_date FROM account_state")
    assert {r["external_id"]: (r["dated_balance"], r["dated_balance_date"]) for r in rows} == {
        "dated": ("10.00", "2026-08-24"),
        "undated": (None, None),
        "legacy": (None, None),
    }
    upgraded.close()


NOON = "2026-08-24T12:00:00Z"


def _tip(block_time="2026-08-24T11:50:00Z", *, chain="main", height=900_000, headers=900_000):
    return {"chain": chain, "height": height, "headers": headers, "block_time": block_time, "checked_at": NOON}


@pytest.mark.parametrize(
    ("tip", "expected"),
    [
        (_tip(), "current"),
        (_tip("2026-08-24T09:00:00Z"), "current"),  # exactly the limit
        (_tip("2026-08-24T08:59:59Z"), "behind"),
        (_tip("2026-08-24T13:30:00Z"), "current"),  # a block time ahead of this clock
        (_tip(headers=900_005), "current"),
        (_tip(headers=900_006), "behind"),
        (_tip(height=900_006), "current"),  # blocks past the headers count are not lag
        (_tip(None), "unknown"),
        (_tip("2026-08-01T00:00:00Z", chain="regtest"), "current"),
        (_tip("2026-08-01T00:00:00Z", chain="test"), "current"),
        (_tip(None, chain="signet"), "current"),
        (_tip(chain="signet", headers=900_006), "behind"),
        (_tip(None, headers=900_006), "behind"),
    ],
)
def test_chain_lag_states(tip, expected):
    assert chain_lag(tip, 3)["state"] == expected


def test_chain_lag_only_applies_to_feeds_reporting_a_tip():
    assert chain_lag(None, 3) is None
    assert chain_lag({}, 3) is None


def test_chain_lag_is_judged_at_the_refresh_and_says_why():
    by_age = chain_lag(_tip("2026-08-24T06:30:00Z"), 3)
    assert (by_age["tip_age"], by_age["peers_ahead"]) == ("5 hours", False)
    assert node_lag_text(by_age) == "the node's newest block was 5 hours old"
    assert chain_lag(_tip("2026-08-24T06:30:00Z"), 6)["state"] == "current"
    by_peers = chain_lag(_tip(headers=900_008), 3)
    assert node_lag_text(by_peers) == "the node was 8 blocks behind its peers"
    assert chain_lag(_tip("2026-08-24T11:59:00Z"), 3)["tip_age"] == "1 minute"
    assert chain_lag(_tip("2026-08-20T12:00:00Z"), 3)["tip_age"] == "4 days"


def test_tip_age_limit_setting(monkeypatch):
    assert Settings().bitcoin_tip_max_age_hours == 3
    monkeypatch.setenv("TALLY_BITCOIN_TIP_MAX_AGE_HOURS", "12")
    assert Settings().bitcoin_tip_max_age_hours == 12
    monkeypatch.setenv("TALLY_BITCOIN_TIP_MAX_AGE_HOURS", "0")
    with pytest.raises(ValueError, match="TALLY_BITCOIN_TIP_MAX_AGE_HOURS"):
        Settings()
