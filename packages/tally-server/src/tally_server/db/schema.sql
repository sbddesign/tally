-- tally operational state. The hledger journal is the source of truth for the
-- books; the sync tables here are bookkeeping about feeds and can be rebuilt.
-- The user directory at the bottom (users, passkeys, invites, sessions, personal
-- tokens) and account_destinations are not rebuildable: back up tally.db.
-- Destination history survives feed removal; old journal tags do not identify every external account.

-- Import workflow facts and source fingerprints, not accounting balances or transactions.
CREATE TABLE IF NOT EXISTS statement_imports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    book_id TEXT NOT NULL,
    external_id TEXT NOT NULL,
    file_name TEXT NOT NULL,
    file_sha256 TEXT NOT NULL,
    rules_sha256 TEXT NOT NULL,
    files_ready INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending',
    submitted_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    run_id INTEGER,
    message TEXT,
    UNIQUE(book_id, external_id, file_name)
);

-- Non-secret lifecycle metadata survives credential/config removal. Not ledger balances.
CREATE TABLE IF NOT EXISTS feed_retirements (
    connector_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('disconnecting', 'cleanup_failed', 'disconnected')),
    impact_json TEXT NOT NULL,
    started_at TEXT NOT NULL,
    disconnected_at TEXT
);

CREATE TABLE IF NOT EXISTS connectors (
    id            TEXT PRIMARY KEY,          -- e.g. "simplefin"
    kind          TEXT NOT NULL,             -- registry key
    display_name  TEXT NOT NULL,
    enabled       INTEGER NOT NULL DEFAULT 1,
    config_json   TEXT NOT NULL DEFAULT '{}',
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS account_links (
    connector_id   TEXT NOT NULL REFERENCES connectors(id),
    external_id    TEXT NOT NULL,
    book_id        TEXT,
    written_book_id TEXT,                     -- permanent destination once a journal write succeeds
    written_account TEXT,
    ledger_account TEXT,                      -- NULL until mapped
    status         TEXT NOT NULL DEFAULT 'unmapped',  -- unmapped | mapped | ignored
    assert_balance INTEGER NOT NULL DEFAULT 1,
    history_start  TEXT,                      -- YYYY-MM-DD; NULL = default window
    valuation_account TEXT,                   -- book market-value changes here (NULL = flag mismatches instead)
    first_seen     TEXT NOT NULL,
    last_seen      TEXT NOT NULL,
    PRIMARY KEY (connector_id, external_id)
);

CREATE TABLE IF NOT EXISTS staged_accounts (
    connector_id  TEXT NOT NULL,
    external_id   TEXT NOT NULL,
    snapshot_json TEXT NOT NULL,              -- latest ExternalAccount (without transactions)
    fetched_at    TEXT NOT NULL,
    PRIMARY KEY (connector_id, external_id)
);

CREATE TABLE IF NOT EXISTS staged_txns (
    connector_id TEXT NOT NULL,
    external_id  TEXT NOT NULL,
    txn_id       TEXT NOT NULL,
    txn_json     TEXT NOT NULL,
    state        TEXT NOT NULL DEFAULT 'pending',   -- pending | unmapped
    fetched_at   TEXT NOT NULL,
    PRIMARY KEY (connector_id, external_id, txn_id)
);

CREATE TABLE IF NOT EXISTS imported_txns (
    book_id TEXT NOT NULL DEFAULT 'default',
    connector_id TEXT NOT NULL,
    ext_txn_id   TEXT NOT NULL,
    journal_file TEXT NOT NULL,
    run_id       INTEGER,
    imported_at  TEXT NOT NULL,
    PRIMARY KEY (book_id, connector_id, ext_txn_id)
);

-- Statement rows someone deleted. Inbox files are re-read every sync, so a deleted row would return without this.
-- Not rebuildable from the journal: rebuild_index keeps it. amount is NULL when the entry had no single wallet amount.
CREATE TABLE IF NOT EXISTS deleted_imports (
    book_id        TEXT NOT NULL,
    connector_id   TEXT NOT NULL,
    ext_txn_id     TEXT NOT NULL,
    ledger_account TEXT,
    posted         TEXT NOT NULL,
    amount         TEXT,
    currency       TEXT,
    deleted_at     TEXT NOT NULL,
    source_known   INTEGER NOT NULL DEFAULT 0, -- 0: posted/amount came from a journal entry that may have been edited
    matched_ext_id TEXT, -- the new row flagged as this one under another ID; stays flagged while it is in the book
    base_id        TEXT, -- the row's code, from import_sources; NULL when that isn't known
    PRIMARY KEY (book_id, connector_id, ext_txn_id)
);

-- What a file feed said about each row it wrote. A journal entry can be edited later, so only this can tell a
-- corrected source row from an edited entry. rebuild_index keeps it. Rows imported before this table have none.
CREATE TABLE IF NOT EXISTS import_sources (
    book_id      TEXT NOT NULL,
    connector_id TEXT NOT NULL,
    ext_txn_id   TEXT NOT NULL,
    posted       TEXT NOT NULL,
    amount       TEXT NOT NULL,
    currency     TEXT NOT NULL,
    base_id      TEXT, -- the row's ID before any position suffix; NULL on rows imported before this was kept
    PRIMARY KEY (book_id, connector_id, ext_txn_id)
);

-- What a sync is about to write. Not evidence until that exact entry is in the journal: a rejected write must not
-- replace what import_sources knows, and a row restored by hand under the same ID is not the one the file described.
CREATE TABLE IF NOT EXISTS pending_import_sources (
    book_id      TEXT NOT NULL,
    connector_id TEXT NOT NULL,
    ext_txn_id   TEXT NOT NULL,
    posted       TEXT NOT NULL,
    amount       TEXT NOT NULL,
    currency     TEXT NOT NULL,
    journal_file TEXT NOT NULL,
    entry        TEXT NOT NULL,
    base_id      TEXT,
    PRIMARY KEY (book_id, connector_id, ext_txn_id)
);

CREATE TABLE IF NOT EXISTS account_state (
    connector_id         TEXT NOT NULL,
    external_id          TEXT NOT NULL,
    last_balance         TEXT,
    last_balance_date    TEXT,
    last_balance_date_reported INTEGER,      -- NULL on legacy rows; 0 when the connector used a refresh-date fallback
    max_balance_date     TEXT,               -- most recent source date ever observed; detects a backwards report
    dated_balance        TEXT,               -- latest balance the source itself dated; survives undated refreshes
    dated_balance_date   TEXT,
    opening_undated      TEXT,               -- set while an opening from an undated figure is unconfirmed; the date it was written
    balance_unreported   INTEGER NOT NULL DEFAULT 0, -- the last refresh had transactions but no balance; the last_* figures are older
    opening_held         INTEGER NOT NULL DEFAULT 0, -- a first sync's opening is waiting, and valuations with it
    opening_stuck        TEXT,               -- why it can't be worked out and the ways out; NULL while waiting on an overlap
    last_asserted_balance TEXT,
    last_asserted_date   TEXT,
    last_window_end      TEXT,
    needs_reconciliation INTEGER NOT NULL DEFAULT 0,
    delta                TEXT,
    last_synced_at       TEXT,
    PRIMARY KEY (connector_id, external_id)
);

CREATE TABLE IF NOT EXISTS sync_runs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    connector_id  TEXT NOT NULL,
    started_at    TEXT NOT NULL,
    finished_at   TEXT,
    status        TEXT NOT NULL,              -- queued | running | done | partial | failed
    window_start  TEXT,
    window_end    TEXT,
    requests_used INTEGER NOT NULL DEFAULT 0,
    txns_new      INTEGER NOT NULL DEFAULT 0,
    txns_skipped  INTEGER NOT NULL DEFAULT 0,
    accounts_json TEXT,                       -- per-account summary
    error         TEXT,                      -- why a run failed (NULL when status is done)
    warning_groups TEXT,                     -- structured retained feed caveats
    warnings      TEXT,                      -- JSON list: caveats of a done run (connector + delta warnings)
    git_sha       TEXT,
    dry_run       INTEGER NOT NULL DEFAULT 0
);

-- One connection fetch can succeed for one book and fail for another.
CREATE TABLE IF NOT EXISTS book_sync_runs (
    run_id INTEGER NOT NULL,
    book_id TEXT NOT NULL,
    status TEXT NOT NULL,
    txns_new INTEGER NOT NULL DEFAULT 0,
    txns_skipped INTEGER NOT NULL DEFAULT 0,
    error TEXT,
    git_sha TEXT,
    PRIMARY KEY (run_id, book_id)
);

-- ---------------------------------------------------------------- users
-- People invited by whoever holds the shared API key. Not rebuildable.

CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    name          TEXT NOT NULL UNIQUE COLLATE NOCASE,
    handle        BLOB NOT NULL UNIQUE,             -- WebAuthn user.id: 32 random bytes, never the name
    created_at    TEXT NOT NULL,
    last_seen_at  TEXT
);

CREATE TABLE IF NOT EXISTS passkeys (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    credential_id TEXT NOT NULL UNIQUE,             -- base64url, exactly as the browser sends it
    public_key    BLOB NOT NULL,                    -- COSE key from the registration ceremony
    sign_count    INTEGER NOT NULL DEFAULT 0,
    transports    TEXT,                             -- JSON list, or NULL
    backed_up     INTEGER NOT NULL DEFAULT 0,       -- synced to a cloud keychain
    name          TEXT NOT NULL,                    -- "iPhone", "YubiKey": the user's own label
    created_at    TEXT NOT NULL,
    last_used_at  TEXT
);

CREATE TABLE IF NOT EXISTS invites (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash    TEXT NOT NULL UNIQUE,             -- sha256 of the URL token; the token itself is shown once
    name          TEXT NOT NULL,
    handle        BLOB NOT NULL,                    -- becomes users.handle when the invite is accepted
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL,
    used_at       TEXT,
    revoked_at    TEXT,
    user_id       INTEGER REFERENCES users(id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    id_hash       TEXT PRIMARY KEY,                 -- sha256 of the cookie value
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    created_at    TEXT NOT NULL,
    expires_at    TEXT NOT NULL,
    last_seen_at  TEXT
);

CREATE TABLE IF NOT EXISTS api_tokens (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    token_hash    TEXT NOT NULL UNIQUE,
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    name          TEXT NOT NULL,                    -- "laptop", "work mac"
    created_at    TEXT NOT NULL,
    last_used_at  TEXT
);

CREATE TABLE IF NOT EXISTS webauthn_challenges (
    challenge     TEXT PRIMARY KEY,                 -- base64url of the random bytes we handed the browser
    kind          TEXT NOT NULL,                    -- register | login
    subject       TEXT,                             -- "invite:<id>" | "user:<id>" | NULL (usernameless login)
    expires_at    TEXT NOT NULL
);

-- A removed feed can be reconnected, but accounts with history must retain their destination.
CREATE TABLE IF NOT EXISTS account_destinations (
    connector_id TEXT NOT NULL,
    external_id TEXT NOT NULL,
    book_id TEXT NOT NULL,
    ledger_account TEXT NOT NULL,
    PRIMARY KEY (connector_id, external_id)
);

-- Bitcoin setup may outlive a browser session. Credentials remain in the secrets directory, never here.
CREATE TABLE IF NOT EXISTS bitcoin_setup_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    connector_id TEXT NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    progress REAL,
    error TEXT,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    form_json TEXT,
    import_seconds INTEGER
);

-- Agent connections are separate from human credentials. Removing a person revokes their agents.
CREATE TABLE IF NOT EXISTS agent_connections (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    book_scope_json TEXT,                       -- NULL = all books; otherwise JSON list of permitted book ids
    created_at TEXT NOT NULL,
    last_used_at TEXT
);

CREATE TABLE IF NOT EXISTS feed_warning_reviews (
    connector_id TEXT NOT NULL,
    group_key TEXT NOT NULL,
    state_json TEXT NOT NULL,
    PRIMARY KEY (connector_id, group_key)
);
