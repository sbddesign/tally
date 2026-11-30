---
name: tally-feeds
description: "Guide the human operator through bank or wallet onboarding, then link existing tally feeds, import manual statements, and diagnose synchronization or reconciliation differences."
---

Use tally's live MCP/HTTP tool manifest. Select the intended book with `list_books` and pass its `book` ID
on calls. The corresponding HTTP path is `/v1/books/{book_id}/tools/{name}`. Credentials remain separately
revocable agent credentials from Settings → Agent connections; a skill does not grant access by itself.

Agents cannot manage credentials, users or other agents, even with an operator-minted connection. Connecting,
re-keying and removing feeds, and Bitcoin setup/resume, belong to the human operator in the browser. Never
request setup tokens, API keys, RPC passwords, seed words or spending private keys in chat.

Feeds are shared across the instance. Sync can affect accounts in several books, even when invoked from
one book. Read the destination IDs in `list_feeds` before acting.

## Banks and credit cards

`list_feed_types` describes supported providers. Direct the operator to **Feeds → Connect a feed** to enter
credentials privately. After they complete setup, inspect `list_feeds` and assign each intended external
account through `link_feed_account`. Use an `assets:*` path for cash and `liabilities:*` for debt.
That tool binds the discovered account to the selected book and uses the server's permanent ownership rules.

An account with imported history cannot silently move to another book. Treat an ownership conflict as a
real constraint and explain the affected account. Do not reconnect under a new ID to bypass duplicate
protection or move history. If a credential expires or disconnection is requested, direct the operator to
the feed's **Update credential** or **Remove** control. Agents cannot perform those operations.

## Bitcoin wallets

The operator uses **Feeds → Connect a feed → Bitcoin**, entering node RPC credentials privately and choosing
public xpubs, receive/change descriptors, or an existing watch-only wallet. A birthday bounds the scan;
multisig also needs threshold and script type. Progress and resume controls stay in the operator's browser.
After discovery, use `list_feeds` and link wallet accounts to the intended book like other feeds.
`refresh_bitcoin_price` writes a USD valuation quote, not a BTC movement.

## Manual accounts and CSV statements

`add_manual_account` creates an asset/debt account with an import folder. `add_account` creates only a
ledger/category declaration and is not a substitute for that folder. Opening balances are optional; supplying
one records money. Avoid duplicating an opening balance already covered by imported history.

For CSVs, inspect the user's actual headers and a representative row. Construct self-contained hledger CSV
rules with the correct date format, signed amount and source transaction ID. `preview_statement_import`
accepts account, filename, CSV text and rules; returns parsed rows/count plus a staged file token. Check the
preview's wallet movement, currency, dates and fees before calling `commit_statement_import` with that token.
Rules cannot include or read external files. Do not guess columns, invent IDs on every retry, or double-book
fees already included in the wallet's net amount. Structured data can use `import_transaction` directly.

`record_statement_balance` records an observed balance on a date; a positive debt balance means amount owed.
It does not authorize making up a balancing expense. Compare ledger and institution figures in `list_feeds`:
look for missing/duplicated entries, sign/currency errors, fees, opening balances and date cutoffs. Correct the
identified transaction through inspection/editing, then refresh and check again. Generated assertion files
belong to the sync service. Never remove one merely to make a check pass.

## Deleting an unused manual account

`delete_account` removes an unused account's declaration, mapping and pending manual uploads. It refuses
any recorded activity, including balance checks and transactions that net to zero, and any child accounts.
Double-check the book and exact account path using the live account and feed lists. Explain those consequences
and ask for explicit confirmation of the exact account; an existing explicit confirmation in this conversation
is sufficient. Triple-check the confirmed book/path when setting `account` and `confirm_account`. Never delete
on a guess or erase transactions to make an account eligible. Verify both lists afterward before reusing a name.
Deleting an unused bank-account mapping does not disconnect the feed or remove its credentials.

For incorrect imported rows, `delete_transaction` uses the ID and revision from a fresh inspection for each
individual removal. Correct the underlying CSV/source before refreshing so the wrong rows do not return.
Report reconciliation differences and preserve observed statement balances.

## Synchronization and missing capabilities

`sync_feed` starts a run; `sync_run_status` reports completion and per-book errors/counts.
`list_sync_runs` exposes recent failures. Existing provider budgets and connector locks apply: on a budget
or running-job conflict, report the pending state and avoid a tight retry loop. A partial run is not a success
for all accounts. Once complete, verify the intended book/account outcome.

After a connection failure, check `list_feeds`, `list_sync_runs` and any returned sync run ID before repeating
a sync request. The server may have accepted it despite the lost response. Report uncertain outcomes if the
server stays unreachable; ask the operator to check interrupted setup in their browser.

If discovery lacks a needed tool, identify the installed server/client release mismatch and required tool.
Do not substitute unrelated APIs, use someone else's credential, or claim the feed was connected.
