# tally

A self-hosted, agent-friendly accounting engine built on [hledger](https://hledger.org).

* **Your books are plain text.** The ledger is an ordinary hledger journal
  directory on your server (git-tracked if you like). Ledger totals come from
  running the real `hledger` over those files; there is no other store of
  transactions to export from. Balances your feeds report are shown beside them
  for comparison.
* **Bank feeds become journal entries.** Connectors pull balances and
  transactions from institutions (first: [SimpleFIN Bridge](https://beta-bridge.simplefin.org),
  which covers most US banks, cards and brokerages) and append them to the
  journal. Stable IDs help prevent repeat imports. Review overlapping uploads
  for possible duplicates.
* **A local model keeps the books with you.** The accounting agent runs on
  your own machine against Ollama (`gemma4:e4b-it-qat`), with prompts optimized
  by GEPA. Its only side effects are calls to the tally API — it cannot reach
  the internet or touch files.
* **Private by construction.** The server is reachable over Tailscale only, and
  access to your books requires the shared server key, a person's passkey
  (browser) or a dedicated agent credential. Whoever holds the key invites people by name.
  You can also connect your chosen MCP agent; data it reads follows that agent’s model/provider settings.

```
laptop ──────────────────────────────┐        home server (Tailscale)
  tally-tui ⇄ tally-agent ⇄ Ollama   │  HTTP   ┌──────────────────────────────┐
  (ratatui)   (DSPy ReAct)           ├────────▶│ tally-server (FastAPI + HTMX)│
browser ─────────────────────────────┘         │   ├─ tally-core → hledger    │
                                               │   ├─ connectors → SimpleFIN  │
                                               │   └─ SQLite (sync state,     │
                                               │      people & passkeys)      │
                                               │ /data/journal/*.journal (git)│
                                               └──────────────────────────────┘
```

## Packages

| package | what |
|---|---|
| `packages/tally-core` | hledger wrapper (`Ledger`), atomic `JournalWriter` (lock → write → `hledger check` → rollback → git), multi-file journal layout, the 16 accounting **tools** |
| `packages/tally-connectors` | `Snapshot`/`ExternalAccount` models and the SimpleFIN, Strike, Stripe, PayPal and filedrop connectors; add more under `tally_connectors/<kind>/` and `@register` them |
| `packages/tally-server` | FastAPI API (`/v1/...`), read-only web UI, sync engine + SQLite state, scheduler, `tally-server` CLI |
| `packages/tally-agent` | DSPy/GEPA agent whose tools are HTTP calls to the API; eval + optimize harness; JSON-lines server for the TUI |
| `tui/` | Rust ratatui chat client (`tally-tui`) — see [PROTOCOL.md](PROTOCOL.md) |
| `deploy/` | Dockerfile, compose, Tailscale notes |

## Alpha self-hosting

The current release candidate is **v0.1.0-alpha.6**, adding warnings when a file changes an imported row,
a flag on rows a second upload brought in under new IDs, a hold on deleted rows whose repeated code moves, and no
valuation adjustment from a balance summed from the rows or from a Strike currency with no reported balance.
Candidate preparation does not publish a release: check
[GitHub Releases](https://github.com/sbddesign/tally/releases) before installing.
Start with the
[version-pinned NixOS guide](deploy/NIXOS.md), [candidate notes](docs/releases/v0.1.0-alpha.6.md)
and [maintainer release runbook](deploy/RELEASING.md). NixOS x86_64-linux is the
initial validation target; other flake outputs are not a tested support matrix.
Alpha upgrades may break compatibility. Server releases and separately served
client `dist/` files have distinct deployment steps. See [prebuilt MCP for NixOS](deploy/MCP_RELEASE.md)
for the artifact path, platform scope and clean-client installation check;
alpha.1 remains source-only.

## Quick start (development, everything on one machine)

Prerequisites: [uv](https://docs.astral.sh/uv/), [hledger](https://hledger.org/install.html) (`brew install hledger`),
[Ollama](https://ollama.com) with `ollama pull gemma4:e4b-it-qat`, a Rust toolchain for the TUI.

```sh
make sync                                   # uv sync --all-packages --all-extras
make test                                   # pytest + cargo test

export TALLY_API_TOKEN=dev TALLY_JOURNAL_DIR=./data/journal TALLY_DB=./data/tally.db
uv run tally-server init                    # creates main/accounts/prices journals + tally.db
uv run tally-server serve                   # http://127.0.0.1:8420  (UI: /login, API docs: /v1/docs)

# in another shell
export TALLY_URL=http://127.0.0.1:8420 TALLY_API_TOKEN=dev
uv run tally-agent ask "what is my net worth?"
cargo install --path tui && tally-tui       # full chat UI
```

Try it on sample data: copy `packages/tally-core/src/tally_core/fixtures/sample.journal` to
`$TALLY_JOURNAL_DIR/main.journal` before `serve`.

## Connecting a bank feed (SimpleFIN)

1. Create an app connection on SimpleFIN Bridge and copy the one-time setup token.
2. In the UI, signed in with the shared key → **Feeds → Connect a feed → SimpleFIN Bridge**, paste the token.
   tally exchanges it for the access URL, stores that under `$TALLY_SECRETS_DIR/simplefin` (0600, never shown
   again) and immediately looks for your accounts (balances only, nothing written).
3. On the feed's card, map each discovered account to a ledger account (declare new ones inline), then
   **Refresh** — or ask the agent: *"refresh my Ally checking"*.

The same card offers **Update credential** when the Bridge connection lapses and **Remove**, which forgets the
feed's credential and links but keeps everything it imported in the journal. Connecting, re-keying and removing
feeds need the shared key; anyone signed in can refresh, link and upload. On the server instead:
`tally-server simplefin claim '<token>'` does the same claim and `tally-server connectors remove <id>` the same
removal.

### Feed data age

For each mapped live account, Feeds and Balances show when the source's reported balance date is old; Activity
collects affected accounts into one notice, and Sync runs show the date reported by each refresh. A successful
refresh can still return an old balance. Refresh that feed again; if its data stays old, use **Update credential**
on Feeds or check the provider connection. A balance date moving backward is flagged more strongly even if it is
still within the age limit. These indicators do not change journal amounts or the refresh result.

The default limit is **7 calendar days for SimpleFIN** (bank feeds commonly pause over weekends or holidays) and
**2 days for Bitcoin, Strike, Stripe and PayPal** (their balances normally update daily or more often). Set
`TALLY_FEED_STALE_DAYS_SIMPLEFIN`, `_BITCOIN`, `_STRIKE`, `_STRIPE` or `_PAYPAL` to an integer from 1 to 365 to
adjust a kind's limit. For Bitcoin, Strike, Stripe and PayPal, the balance date is the refresh date, so "stale"
measures time since the last refresh, not the age of the provider's underlying data (a Bitcoin node has
[its own check](#connecting-a-bitcoin-wallet-your-own-bitcoin-core-node)). With the scheduler off (the
default), a manual feed that is not refreshed over a weekend may show a stale notice. Manual accounts and undated
file uploads have no feed-age indicator.
If a feed gives no date for an account's balance on its first sync, the opening balance still comes from that figure, or
a later dated balance could never add one once rows exist. The account shows **opening balance not confirmed** until a
balance dated on or after the opening's cash lands on that account agrees with the book. If the figure was old, the next dated balance reports the
difference, and the opening entry stays in the journal until someone corrects it. A balance check written before this date tracking looks the same as
a real dated one: it stays while the books meet it and is replaced by the next dated balance, and nothing marks it.
On upgrade, SimpleFIN's regression baseline begins with the next refresh that includes a source-reported balance
date; older stored dates could have been refresh-date fallbacks.
If SimpleFIN omits a balance date, the account shows **No source date** on Feeds and Balances and in Activity, even
after repeated successful refreshes. Those refreshes still import transactions, but they add no new balance assertion
or valuation adjustment, and the balance is shown as not checked. The last balance the feed dated stays asserted while
the book still meets it, and `check_book` fails if it stops meeting it. Refresh again or check the feed connection;
legacy rows without a recorded source-date flag retain their previous display until their next refresh.

## Connecting Strike

**Feeds → Connect a feed → Strike**, paste an API key made in the Strike dashboard with the read scopes (balances,
deposits, payouts, receives, invoices, payments, currency exchanges, events). tally checks the key with one request
before storing it, then finds the USD and bitcoin balances as two accounts to link.

Strike imports only API-visible history. Payments and exchanges are discovered
through the events feed; deposits without settlement dates stay out of dated
transactions. The first opening balance is the current balance minus recovered
movements, so it can absorb missing history (even as a negative asset opening).
A matching balance is not proof that all statement activity was imported.

An empty payout response now produces a coverage warning. The
[official payout reference](https://docs.strike.me/api/get-payouts/) documents total
`count`, `isCountUnknown` and pagination, but does not establish a historical
retention window. Do not assume the dashboard and partner API expose identical
activity. Compare a redacted authenticated response and the statement to diagnose
missing withdrawals; absence of a required read scope is a fatal 401/403, not an
empty successful history. Malformed, repeated, changing or incomplete pages abort
the sync before any partial opening balance is written.

For recovery, retain exact native IDs and explicit statement dates. Do not simply
append missing rows to an already seeded account: its opening balance must be
reconciled in the same operation, or money can be counted twice. A generic CSV
filedrop ID is not interchangeable with a native Strike payout/deposit ID.

## Connecting Stripe

**Feeds → Connect a feed → Stripe**, paste a **restricted** API key. In the Stripe Dashboard (Developers → API
keys → Create restricted key), set **Read** on **Balance** and **Payouts** and leave everything else at **None**.
Full secret keys (`sk_…`) are refused; tally only reads. One request checks the key before it is stored, and the
feed remembers whether the key is test mode (`rk_test_`) or live (`rk_live_`) and refuses a key from the other
mode later, so test data never reaches real books. A missing permission fails the refresh with Stripe's own message,
which names the permission. If your Dashboard labels balance history separately ("Balance transaction sources"),
give that Read too.

Each currency is one account to link (`balance:usd` → e.g. `assets:stripe:usd`), checked after every refresh
against Stripe's balance (available + pending). Linking also declares the accounts its entries post to:
`assets:transfers:stripe` (money on its way to or from the bank), `expenses:fees:stripe` and
`assets:stripe:reserved`. A new link imports from today, because earlier Stripe deposits are usually already booked
from the bank feed; set **Import history from** on the link to go further back once those deposits are refiled.

Every Stripe balance transaction (`txn_…`) becomes up to three entries that add up to its net: the gross amount
(sales, refunds and disputes against `equity:unclassified` for the agent to file; payouts and top-ups against the
clearing account; Stripe service fees against the fee account), its processing fees (`txn_…:fee`, to the fee
account) and any tax on those fees (`txn_…:fee:tax`). For automatic payouts, once Stripe can list a payout's
contents, a note with no postings (`ext_id:stripe:po_…:breakdown`) records which transactions it paid out and
their totals.

**Payouts and the bank feed.** The payout moves money from the Stripe account to the clearing account; the bank
feed's deposit arrives separately against `equity:unclassified`. Filing that deposit to the clearing account (the
agent's `categorize_transaction`) closes the pair, so nothing is counted twice. After each refresh tally looks for
the deposit in the same book and reports it as a feed caveat on **All runs**: one match to file, an ambiguous
match (several rows or several equal payouts), a deposit already booked as income (counted twice), or a payout
still unmatched a week after its arrival date. It never edits the bank row itself. Top-ups and Stripe debits from
your bank work the same way in the other direction; a failed or canceled payout returns through the clearing
account on its own.

Known limits: manual and Instant Payouts have no breakdown note (Stripe lists payout contents only for standard
automatic payouts). Connect, Issuing, Treasury, Stripe Tax funds and other balance types tally does not model stop
the refresh with an error naming the transaction, rather than being imported wrongly; activity on Issuing, reserve
or prefunding balances is reported as a caveat and not imported. Ugandan shillings (UGX) are refused until a real
account confirms Stripe's minor unit for them. Dates are UTC. No card data, customer emails or
addresses are imported.

## Connecting PayPal

In [PayPal Apps & Credentials](https://developer.paypal.com/api/get-started/), make a dedicated REST app for the
merchant account and copy its client ID and secret. The app's token must have the reporting read scopes
`reporting/search/read` and `reporting/balances/read` shown in [PayPal's reporting API spec](https://github.com/paypal/paypal-rest-api-specifications/blob/main/openapi/reporting_transactions_v1.json).
As the operator, choose **Feeds → Connect a feed → PayPal**, enter those credentials, and enter `sandbox` or `live`
as the environment. Tally checks both reporting endpoints before storing the secret, and refuses changing a feed
between sandbox and live. It only reads reporting data; the OAuth token exchange is its sole POST request.

Link each discovered currency balance separately (`balance:usd` → `assets:paypal:usd`, for example). Tally checks
each linked account against PayPal's **total** balance at the reported time, including withheld funds. It imports
payments and refunds at their gross amount, with PayPal's signed fee in a separate expense entry (a returned fee
credits that expense account). It books bank withdrawals
to `assets:transfers:<feed>`, then uses the same suggestion-only matcher as Stripe: file the bank feed's deposit
to that clearing account to close the transfer. Tally never creates a bank deposit itself. Bank funding uses the
same account in the opposite direction. A conversion's two per-currency movements post against
`equity:conversion:paypal:<feed>`, declared as hledger type `V`; that account retains a two-currency residue by
design. Tally does not infer or write market prices from PayPal's exchange rate.

New links start at today to avoid re-counting earlier bank deposits. To backfill, choose **Import history from**
and review earlier bank deposits for duplicate income. [Transaction Search](https://github.com/paypal/paypal-rest-api-specifications/blob/main/openapi/reporting_transactions_v1.json)
can lag by **up to three hours**, permits **31-day** query windows, and exposes only the **previous three years**.
Tally cuts its reporting view off three hours before the current time, splits longer backfills into 31-day calls,
halves a range when it reaches PayPal's 10,000-record search cap, and overlaps later refreshes. Pending (`P`) rows
stay staged without a journal entry until they settle. A conversion missing its second currency leg pauses the feed's journal import with a
warning, so an opening balance cannot absorb that leg before the pair arrives; an inconsistent or persistently
incomplete pair fails the refresh. A previously imported row that later reports reversed (`V`) or denied (`D`)
stays unchanged and produces a warning; the separate refund/reversal row must carry the money. A denied (`D`) row
that was never imported is skipped with a warning, and a staged pending entry for it is cleared. A denial of a
previously imported pending row fails for operator repair. A reversed (`V`) row never imported also fails closed:
inspect the source for its separate refund/reversal row, then, if that row's history must be excluded, edit the
linked PayPal balance on Feeds and set **Import history from** to the day *after* the V row's date, then refresh.
This deliberately excludes all older rows from future imports, so review the opening balance and any omitted
history before using it. The exact shape of full refunds is a pre-GA sandbox check in
#187. Unsupported hold/reserve event codes
(including T1110/T1111, T15xx, T21xx, T2301, T0700/T0800) still fail closed; their effect on total versus available
balance needs sandbox verification. The sandbox checklist also covers pending rows in total balance, multi-page
`total_items` semantics, and PayPal account-time-zone dates.
The connector currently has only synthetic saved-response tests; a PayPal sandbox app is still needed for live
acceptance.

What a sync writes (`imports/simplefin/YYYY-MM.journal`, append-only):

```
2026-08-20 * Costco  ; ext_id:simplefin:TRN-8f1a, connector:simplefin
    ; memo: POS PURCHASE
    assets:bank:ally-checking                $-42.18
    equity:unclassified
```

New transactions post to `equity:unclassified` until you (or the agent)
recategorize them by editing that one line; the `ext_id` tag is what makes
re-runs idempotent. On the first sync of an account tally writes an opening
balance so the ledger matches the bank, and after every sync it regenerates
`imports/simplefin/assertions.journal` with one balance assertion per account
that agrees with the bank; accounts that don't are flagged **needs
reconciliation** with the difference, never silently adjusted. Imports are
committed before the assertions are regenerated, so bank data that arrives
late (dated on or before the last assertion) is never rejected by a stale one.

## Accounts and categories through your agent

Ask your connected agent to create income or expense categories, assets, liabilities, or equity accounts.
The book-scoped `add_account` tool is available over MCP and HTTP with your existing agent credential.
It declares an account explicitly and safely handles retries, so an agent can create the destinations
before importing transactions. See [account creation](docs/ACCOUNT_CREATION.md).

## Accounts you keep yourself (manual accounts)

For money no aggregator reaches — a workplace 401(k) whose provider only exposes
its IRA portal to aggregators, Venmo, an HSA, a loan — create the account in the
UI and feed it yourself. Nothing to enable:

1. **Balances → Add account**: a name, asset or debt, the currency, an optional
   starting balance as of a date, and for a 401(k)/brokerage the *market-valued*
   box (which books whatever a statement balance doesn't explain to
   `income:unrealized-gains:<name>`). The ledger path defaults to `assets:<name>`
   or `liabilities:<name>` and can be edited.
2. On the account's page, **Import statement**: upload the provider's export, match its
   columns (date, description, one signed amount column or separate money-in /
   money-out columns, optional id and memo, the date format, header lines to
   skip), preview the transactions hledger reads from it, then import. The
   mapping is saved as an [hledger CSV rules file](https://hledger.org/hledger.html#csv)
   beside the upload, so nothing but hledger ever turns a row into a number. Submission returns to
   the account's **Statement history**, where pending, processing, completed and failed imports have
   their own entries. Four quarterly statements are four events on the same account. **Import details**
   explains the result; **Retry import** recovers pending or failed work. Accepting the upload alone
   does not mean it reached the books. Source files and rules are retained for later processing.
3. **Record a balance**: a statement date and balance. Transactions dated on or
   before it must add up to it; a market-valued account books the difference as
   unrealized gains, any other account is flagged for reconciliation.

Later top-ups go through the agent (*"add a $500 HSA contribution today"*) or another
import; rows already in the books (same id, or same date, amount and description)
are skipped. The first statement balance becomes the opening balance; every later
statement date on a market-valued account posts one `Valuation adjustment`. Only a
balance you recorded counts: with no `balances.csv`, the balance is just the sum of the
rows, so a row that changed or left the file posts no adjustment and shows as a
difference to review. The same goes for a Bitcoin wallet, whose balance is the sum of its
transactions.
Correcting an already-booked statement balance produces a warning, never a second
adjustment. A workable routine for PDF-only providers: ask the agent to transcribe
each quarterly statement into contribution rows, import them, record the balance.

Under the hood these accounts live on a built-in **filedrop** feed called
`manual` (`$TALLY_INBOX_DIR/manual/<account>/`). Its controls live on the account, not in the active
Feeds list. **Statement processing → Refresh statements** processes retained files and recorded balances
across all manual accounts/books; result counts are shared, not totals for a single upload. Custom filedrop
feeds remain accessible under **Feeds → File sources · advanced**.
Power users can drive the same mechanism by hand, or register further filedrop
feeds per institution:

```sh
tally-server connectors add acme --kind filedrop --name "Acme Retirement"   # no secret; inbox at $TALLY_INBOX_DIR/acme
tally-server files add acme 401k balances.csv contributions.csv             # or upload from the Feeds page / the API
tally-server sync run acme                                                   # discovers the `401k` folder as an account
```

The inbox has one folder per account (the folder name is the external account id):

| file | what it is |
|---|---|
| `*.csv` | transactions. tally's canonical layout is `date,amount,description[,id][,memo]` (ISO dates, positive = money in). Other layouts use an hledger rules file next to it (`<name>.csv.rules`, or `csv.rules` for the whole folder). All postings are retained; `account1` is remapped to the linked wallet. See `tally_connectors/filedrop/rules/` for examples. |
| `balances.csv` | `date,balance[,currency]` — dated statement balances, one line per statement (an optional `date,...` header line is allowed; every other line must parse or the refresh fails) |
| `account.json` | optional `{"name", "institution", "currency"}` |

Uploads are stored under a lowercase basename (the connector only reads `*.csv`, `balances.csv`, `account.json`, `csv.rules`). Every refresh reads everything; the `ext_id` index skips matching transaction IDs. tally reads only the
first rows of an upload to draw the mapping form; every imported number is hledger's, so a bad row fails the refresh
with hledger's message instead of importing half a file. Files dropped straight into a folder skip the preview.

CSV identity depends on the mapped `id`/hledger `code`, or otherwise the parsed date, amount and description.
Use the bank's unique transaction reference whenever available and keep mappings consistent between exports.
Changing the mapping (including adding an ID later) or a bank changing a description can produce new IDs and duplicates.
Matching IDs across files are imported once; repeated rows within one file retain occurrence suffixes.
Cross-file matches produce a refresh warning naming the files and transaction positions: without unique references,
overlapping exports and separate identical purchases cannot be distinguished. Check these warnings against a statement,
especially when no independent `balances.csv` exists. Correct the source IDs before re-importing a separate purchase.
This prevents repeat imports under equivalent rules; it does not remove duplicates already in the journal.
Existing duplicates need an explicit reviewed repair, such as `drop_transactions` from the repair-tools PR (#36).

If the book holds more rows with a date and amount than any one current file does, the rows beyond that count are listed
under **Possible duplicates** and the account is not called reconciled. While one is unreviewed, sync books no valuation
adjustment and a first sync holds its opening, because either would hide it. Delete the duplicates through Tally, or mark
them reviewed if they are separate transactions. The next sync then seeds a held opening from the rows that remain.
`check_book` and `list_feeds` report an open flag too. The count is the only evidence: two real same-day, same-amount
purchases in different files are flagged too, and copies whose date or amount differ, or whose date and amount no longer appear in any file, are not.
The upload preview does not show this; it appears on the sync after commit.

### Multi-posting imports and fees

A wallet export's net amount includes fees. For a 1000 sat tip with an 8 sat routing fee, the wallet posts
**-1008 sats**, the tip counter posts **+1000 sats**, and `expenses:fees:lightning` posts **+8 sats**.
It is one balanced transaction with one external ID. [Fee import examples](docs/FEE_IMPORTS.md) show hledger
rules for service/mining fee columns and the structured `import_transaction` tool exposed over HTTP and MCP.
Existing `add_transaction` calls keep their current arguments and behavior.

## Connecting a bitcoin wallet (your own Bitcoin Core node)

In the browser, choose **Feeds → Connect a feed → Bitcoin**. Give a public key (one per line for multisig),
receive/change descriptors, one `<0;1>` multipath descriptor, or an existing watch-only wallet. A full descriptor
pasted in the public-key field uses the same descriptor import path. Enter the node RPC URL and its RPC
username:password. Cookie-file authentication and credential-file paths are available only through the server CLI. Choose a birthday before the first transaction. Only the operator
can connect a wallet, as with other feed credentials.

Usually export account-level extended public keys. Tally appends `/0/*` and `/1/*` directly to each supplied key,
so a master/root xpub usually scans the wrong addresses for an account-based wallet. Some Electrum standard-seed
wallets intentionally use a root key; compare the first receive address with the source wallet before confirming.
Your node derives receive address #0 for this check, and the form shows it beside the confirmation. Every new setup
then shows the same address on its Feeds card and in `tally-server bitcoin add`, so you can compare it during the scan.
Attaching an existing Core wallet shows no address, because tally does not choose its descriptors. Compare in Core.
The key's serialized depth is checked at setup; a pasted origin label alone does not prove its level. For multisig,
match the script used by the wallet: `sh` is legacy P2SH multisig, `wsh` is native SegWit and `sh-wsh` is nested
SegWit. Legacy `sh` multisig is limited to 15 keys, because a larger redeem script exceeds the 520-byte P2SH limit,
and setup refuses more. Use a full output descriptor for a nonstandard derivation. BIP45 wallets (Copay/BitPay,
`m/45'/cosigner/…`) give each cosigner its own path instead of a single `/0/*` layout, so use a full descriptor for
them. A completed multisig scan with zero history and zero balance is a warning to recheck the key level, script type and birthday, and to try the wallet's exported
descriptor; it is not proof that the wallet is empty.

The form suggests an unused connection ID. For multisig, **Required signatures** sits beside the public keys
and must be between 1 and the number of keys. Input, node access, and existing Core wallet conflicts are checked
before a setup is saved; errors stay on the form with validated public keys preserved and the RPC credential cleared.
These checks run during the request, with a 120-second timeout per node RPC call. A slow or unreachable node can
leave the form showing **Checking the wallet…** until a call times out. A reverse proxy with a shorter timeout may
return a gateway timeout while the server continues checking and may start setup; check Feeds before retrying.

The rescan runs in the background. The Feeds card polls progress; closing the page does not stop it. Until Core
reports a scan percentage, which it can't do while importing the keys, the card shows **Setting up the wallet in
Bitcoin Core** and how long Core says the call has run. That is elapsed time, not progress. After a
server interruption or node failure, **Resume setup** uses the saved connection and waits for any scan already
running in Core. If a failed attempt has no saved connection, **Edit setup details** reopens that attempt and
**Save and retry setup** updates it in place. Legacy attempts retain their name and ID; keys and node details that
were never saved must be entered again. **Remove failed setup** clears the failed card without touching the books
or deleting a Core wallet. Removing a saved feed also clears its setup cards.
Refresh and removal refuse while setup owns the connection lock. Setup never imports private keys, and an existing
wallet must have private keys disabled. Node version, chain and foreign-descriptor checks are shared with the CLI.

The API provides `POST /v1/bitcoin/setups`, `GET /v1/bitcoin/setups/{id}` and
`POST /v1/bitcoin/setups/{id}/resume`, all operator-only. The response contains setup status, progress and `first_receive_address` once the node has given it; RPC
credentials are stored only in the existing secrets directory. The CLI remains available:

Tally reads on-chain wallets through a watch-only wallet in **your** Bitcoin Core
node (24.0 or newer). Nothing leaves your machines: the xpub stays on the tally
server, and tally only ever talks to the node you point it at.

```sh
# single-sig: an xpub / ypub / zpub as your wallet exports it, optionally with its [fingerprint/path] origin
tally-server bitcoin add coldstorage --xpub 'zpub6r…' --birthday 2023-01-01 \
    --rpc-url http://127.0.0.1:8332 --rpc-auth 'tally:…' --name "Cold storage"
# 2-of-3 multisig
tally-server bitcoin add vault --xpub 'Zpub…' --xpub 'Zpub…' --xpub 'Zpub…' --threshold 2 --rpc-auth @/path/rpc-auth
# full receive/change descriptor (also accepted through --xpub)
tally-server bitcoin add vault --descriptor 'sh(sortedmulti(2,tpub…/0/*,tpub…/0/*))' \
    --descriptor 'sh(sortedmulti(2,tpub…/1/*,tpub…/1/*))' --rpc-auth @/path/rpc-auth
# or one multipath descriptor: <0;1> expands to both branches before import
tally-server bitcoin add vault --descriptor 'wsh(sortedmulti(2,tpub…/<0;1>/*,tpub…/<0;1>/*))' --rpc-auth @/path/rpc-auth
# a watch-only wallet you already keep in Core
tally-server bitcoin add hot --wallet my-watch-wallet --cookie-file /var/lib/bitcoind/.cookie
```

`bitcoin add` builds the descriptors (`zpub` → native segwit, `ypub` → wrapped
segwit, `Zpub`/`Ypub` → sorted multisig; a bare `xpub` defaults to native
segwit, `--script` overrides), creates the watch-only wallet `tally-<id>` in
Core, imports the descriptors and waits while Core rescans from the birthday
(minutes with `blockfilterindex=1`, hours without, on a full node; Ctrl-C is
safe — Core keeps going and re-running the command resumes the wait). Then
`tally-server sync run coldstorage` and link the wallet to a ledger account in
the UI like any other feed. Each wallet is its own connector id, so add as many
as you like.

Credentials: `--rpc-auth user:password` (an `rpcauth=` entry in bitcoin.conf is
the durable choice) or `--cookie-file` pointing at Core's `.cookie`, which tally
re-reads on every sync because it changes when bitcoind restarts. Both are
stored under `$TALLY_SECRETS_DIR`, never in the journal.

What a sync writes: one `Received bitcoin` / `Sent bitcoin` entry per
transaction for the amount that actually moved, plus a separate `Network fee`
entry (`ext_id:<id>:tx:<txid>:fee`) so fees can be booked to an expense account
on their own; a consolidation or self-transfer shows up as a fee-only entry.
Unconfirmed transactions stay pending until they have `--min-confirmations`
(default 1; 0 posts as soon as the node sees them). A sync refuses — rather than
importing partial or mixed history — while the node is still syncing, while the
wallet is still rescanning, if the import never completed, or if the Core wallet
holds any descriptor this connector did not configure (re-running `bitcoin add`
with different keys under an existing id is refused for the same reason: delete
that wallet in Core or pick a new id). If a posted transaction is later reorged away it disappears from
the feed; the journal keeps it and the account is flagged for reconciliation.

A node can answer every request while no longer following the chain, so a successful refresh does not show the
balance is current. Each refresh records the node's tip height and block time, shown in the Sync run, and warns on
Feeds, Balances, Activity and the refresh result when the node looks **behind**: on mainnet its newest block was more
than 3 hours old at the refresh (`TALLY_BITCOIN_TIP_MAX_AGE_HOURS`, 1 to 720), or on any network its peers had
announced at least 6 blocks it had not applied. Wallet accounts then show "books match reported balance" instead of
"reconciled". This is separate from feed data age, which only measures time since the last refresh.

The check uses only your node, so no sync tells an outside service that you run a wallet. That sets its limits. A
node isolated from honest peers with a recent-looking tip is not detected, a server clock that is wrong skews the
age, and a real gap between mainnet blocks can pass 3 hours (rare, and it clears at the next refresh after a block).
A node less than 3 hours and 6 blocks behind is not flagged. Block age is not measured on test networks. If the node
will not report its tip's time, the account shows **Chain tip not checked** and the refresh still completes. Nothing
here changes journal amounts or the refresh result.

## Multiple books

Each book is an independent hledger journal directory. Use the Book selector in the browser's navigation or phone
header; URLs such as `/b/default/balances` keep separate tabs and bookmarks tied to their own book. The Books page
creates empty books and renames them. Switching preserves the current section and period; details and forms open
the destination overview, with a warning before unsaved input is discarded.

```sh
tally-server books list
tally-server books create "Business"
tally-server books rename default "Personal"
tally-server --book default accounts list
tally-agent --book default ask "What is my net worth?"
TALLY_BOOK=default tally-agent chat
tally-tui --book default
```

Copy the stable ID printed by `books list` to select another book. `--book` takes precedence over `TALLY_BOOK`.
The terminal `/book` picker restores each book's conversation and transcript for the current session. Switching and
reset are disabled during an active request; reset clears only the selected book. Nothing persists chat to disk.
Ledger commands and APIs may omit selection only while exactly one book exists; unknown IDs always fail.
`serve` validates an explicit selection but never uses it as a shared browser/API current book.

Connections, credentials, request budgets and fetched data are shared. Assign each external account to a destination
book and a declared ledger account. Newly discovered accounts remain unassigned. A connection refresh fetches once
and updates every assigned book, including scheduled refreshes and the agent's refresh tool. Per-book results report
counts, errors and Git commits; `partial` means some books succeeded. Retry normally: journal `ext_id` tags recover
an interrupted index update without reimporting successful writes. Once an account has journal history (including
an opening balance, assertion or valuation), its book and ledger destination cannot change, even after unlinking.
Assignment edits are rejected during refreshes. There is no automatic transfer pairing, history moving, book deletion,
archiving, or combined reporting. Everyone with the existing token can access all books.

`TALLY_SCHEDULER=daily@HH:MM` enables daily connector syncs and BTC/USD price refreshes at that UTC time,
with independent jitter. Docker and Nix default to `daily@06:30`. Prices refresh only for books with non-zero
BTC asset or liability balances, through the ledger's current day. Each successful Coinbase quote is checked
and committed to the book's journal; a failed refresh leaves its saved price unchanged and retries the next day.
`TALLY_SCHEDULER=off` disables both jobs. The manual Bitcoin price button and API remain available on demand.

### Upgrading an existing installation

Startup migration finishes before requests or scheduled jobs start. It backs up an existing database to
`$TALLY_DB.pre-books.bak`, records schema version 1, and registers the original `TALLY_JOURNAL_DIR` as ID `default`,
initially named “My books.” Journals, Git history, connection credentials, inbox paths, manual IDs and sync history
stay in place. The JSON registry lives at `$TALLY_BOOKS_DIR/registry.json`; by default this is `books/` beside the
configured SQLite database. Subsequent books use `<books-dir>/<stable-id>/journal/`. Names never change these paths.
Create and rename reject case-insensitive name collisions (409).
Migration can be retried after interruption. Missing registered journals cause an actionable error: restore the
journal at its registered path; do not initialize an empty replacement. Unavailable books are logged at startup;
healthy books and shared administration remain available. Requests to a missing book fail with `missing_journal`;
corrupt journals report ledger errors. `sync rebuild-index` scans every book and fails without changing the index
if any book cannot be read.

Back up the registry, every registered journal, SQLite, secrets and inbox together. SQLite also retains permanent
account destinations after feed removal (`account_destinations`); older journal tags cannot reconstruct those
external-account mappings. Index rebuilding preserves this metadata; it does not recreate it. Feed removal clears
assertions one book at a time; if a journal write fails, the feed and mappings remain registered so removal can be
retried. Already imported entries remain intact in every book. New manual accounts receive unique
external IDs; existing IDs remain unchanged. For a downgrade, stop the service and restore a coherent pre-upgrade
backup, including SQLite; an older server does not understand multiple-book routing.

## Where data lives

| | |
|---|---|
| `$TALLY_JOURNAL_DIR/` | **the original/default book** — `main.journal` (includes only), `accounts.journal`, `prices.journal`, `manual/YYYY-MM.journal`, `imports/<connector>/…` |
| `$TALLY_BOOKS_DIR/` | book registry and subsequent journals; defaults to `books/` beside SQLite |
| `$TALLY_DB` (SQLite) | sync state: account links, staged/pending data, run history, the `ext_id` dedupe index (rebuildable with `tally-server sync rebuild-index`) — and the people directory: users, their passkey public keys, invites, sessions, personal tokens and agent credentials (hashed), plus permanent destinations retained after feed removal (**not** rebuildable, so back this file up) |
| `$TALLY_SECRETS_DIR/` | connector secrets, one file per connector (for bitcoin wallets: the node's RPC credentials; the xpub lives in `$TALLY_DB`) |
| `$TALLY_INBOX_DIR/` | filedrop feeds: `<connector>/<account>/` folders of uploaded CSV, rules and balance files |

## API

Bearer token on everything under `/v1/` (the shared `TALLY_API_TOKEN`, a personal token, or a dedicated agent credential);
errors are `{"error": {"code", "message"}}`.
Period parameters are natural language (`last month`, `july`, `2026-07`) and are resolved server-side.

* Books: `GET /v1/books`, `POST /v1/books` with `{"name":"Business"}`, `PATCH /v1/books/{book_id}` with `{"name":"Consulting"}`.
* Ledger: under `/v1/books/{book_id}`, `GET /today | /accounts | /balances | /transactions | /prices/{commodity}`, `POST /transactions`.
* Tools: `GET /v1/books/{book_id}/tools` (manifest), `POST /v1/books/{book_id}/tools/{name}` → `{"result": "<text>"}` — the agent's tool set, 1:1
* Who am I: `GET /v1/me` → `{"kind": "operator" | "user" | "agent", "name", "via", "user_id", "agent_id" (agents only)}`
* People (shared key only): `GET /v1/users`, `DELETE /v1/users/{id}`, `GET|POST /v1/users/invites` (`{"name"}` → one-time `url`), `DELETE /v1/users/invites/{id}`
* Sync: `GET /v1/connectors`, `GET /v1/connectors/{id}/accounts`, `PUT …/accounts/{ext}/link`, `POST /v1/connectors/{id}/sync`, `GET /v1/sync/runs[/{id}]`
* Filedrop inbox: `GET /v1/books/{book_id}/connectors/{id}/files`, `POST …/accounts/{ext}/files` (multipart `file`). Uploads cannot target another book's assigned account.

Mapping bodies include `book_id`, for example `{"book_id":"default","ledger_account":"assets:checking"}`.
Legacy ledger, tool and inbox URLs without a book ID work only with one book; otherwise they return HTTP 409
with code `book_required`. Unknown IDs return HTTP 404. Sync run responses include a `books` list with each
book's status, new/skipped counts, error and Git SHA; connection-wide fetch usage and history remain shared.

Interactive docs at `/v1/docs`.

## Installing the agent on another machine (same books)

The server can hand out the client itself, so nobody else needs this repo or a
toolchain. On the machine that builds releases (a Mac builds the Mac TUI):

```sh
export TALLY_HOST=user@your-server     # keep this in a gitignored .envrc, not in the repo
make publish                           # builds dist/ (agent wheel, tally-tui, install.sh, manifest.json) and rsyncs it to the server
```

On the other person's machine (on the tailnet, with [Ollama](https://ollama.com) installed):

```sh
curl -fsSL http://your-server:8420/install.sh | sh
```

It installs `uv` if needed, `tally-agent` (isolated, via `uv tool`), `tally-tui`
into `~/.local/bin`, writes `~/.config/tally/env` with the server URL and the
token it prompts for (their personal token from **Settings → API tokens**, or the
shared key), pulls the model, and checks the connection. Re-run it to update;
the agent warns when its version differs from the server's.

## Connecting your own agent (MCP or HTTP)

1. Sign in to tally in your browser and open **Settings → Agent connections**.
2. Name the agent and create a connection. Copy its credential/configuration now: it is shown once.
3. On the agent's machine, run the displayed install command. Provision the dedicated credential in a private
   tally config file shared by CLI and MCP; see [configuration and precedence](deploy/MCP_RELEASE.md#configure-your-mcp-host).
   Configure the host with the absolute `tally-agent` path and `mcp` argument.
   The operator must first publish an updated client release with `make publish`.

The installer supports `TALLY_MCP_ONLY=1`: it installs the adapter without prompting for a token, installing the
TUI, pulling an Ollama model, or changing an existing tally client configuration. From a source checkout,
`uv sync --all-packages --all-extras` installs the same `tally-agent mcp` command.

The adapter uses standard MCP over local stdio and forwards tool discovery and calls to tally's HTTP API.
It opens no network listener and runs no model. The copied configuration supplies `TALLY_URL`, a dedicated
`TALLY_API_TOKEN`, and an optional default `TALLY_BOOK`. A connection can be scoped to all books or only selected
book IDs. One adapter can serve every book the credential is allowed to see: `list_books` returns
their IDs, and each accounting tool accepts an optional `book` override. Without a configured default, the sole
visible book is automatic; multiple visible books require an explicit ID on every call. Overrides never change the default and cannot bypass server-side scope checks. The adapter
refuses shared administrator keys and personal tokens. MCP clients differ in where they store configuration;
the provided `command`, `args` and `env` fields are the connection details to enter in your chosen app.

For agents with HTTP tools, use the one-time credential as `Authorization: Bearer <credential>`.
List books at `GET /v1/books`, discover tools at `GET /v1/books/{book_id}/tools`, then call
`POST /v1/books/{book_id}/tools/{name}` with a JSON argument object. Responses wrap the result in `result`.
No shell, hledger executable, database access, or shared API key is required on the agent's side.

Agent credentials can read and maintain their permitted books: categorize/edit transactions, rename accounts,
manage statements, link and refresh existing feeds, and, for all-books credentials, create/rename books through tools.
Restricted credentials enumerate only selected books, must use explicit book-scoped tool URLs, cannot create newly scoped-in books by themselves, and refuse shared feed refreshes that would write to books outside their scope.
They cannot manage any credentials, people, passkeys or agent access, even when the operator minted their
credential. Feed connection, credential rotation, removal and Bitcoin wallet setup/resume stay operator-only
in the human interface; these operations are absent from tool discovery and execution. Agents cannot outrank
the person who created their connection. Members can create and revoke their own
connections; the operator can revoke any. Revocation blocks the next request; it does not cancel a request
already executing. Removing a person revokes their agent connections too. Store the copied configuration
privately. Choose an agent you trust with financial data: a cloud-backed agent may send tool results to its provider;
the built-in local Ollama workflow remains available.

### Direct tool calls without a model

`tally-agent tool` calls the same authenticated HTTP tools as MCP; it runs no model
and needs no local hledger or ledger checkout. Use the live server manifest rather
than guessed tool names. Global `--book` and `--url` options precede `tool`:

```sh
tally-agent --book default tool
tally-agent --book default tool categorize_many --describe
tally-agent --book default tool inspect_transactions query=liabilities:credit-card limit=100
```

Simple arguments use `key=value`. Arrays, objects and booleans use JSON values.
For complete requests (including multi-line replacement entries), supply a JSON
object inline, as `--json @request.json`, or via stdin with `--json -`:

```sh
tally-agent --book default tool categorize_many --json @categorize.json
```

```json
{
  "items": [{"ext_id": "source:EXACT_ID_FROM_INSPECTION", "to_account": "expenses:groceries"}],
  "expected_revision": "REVISION_FROM_INSPECTION",
  "ensure_accounts": true
}
```

Inspect all pages with the original revision before planning a batch; use exact
IDs from the returned rows. Review each returned item status and use the returned
revision for subsequent batches. Tool errors exit nonzero; a batch report may still
contain rejected or rolled-back items, so check `results`, not just the exit code.

CLI and MCP read `$XDG_CONFIG_HOME/tally/env` (default `~/.config/tally/env`).
An operator provisions the dedicated agent token once with private file permissions;
see [the handoff recipe](deploy/MCP_RELEASE.md#configure-your-mcp-host). Explicit
environment variables override the file, and CLI flags override both. When `tool`
uses a file-loaded token it prints the authenticated principal to stderr before
execution; stdout remains the tool result. No tool returns a token, and an agent
should never scrape credentials from an MCP host's JSON.

For categorization, call `add_account` if the expense/income category does not exist, then `inspect_transactions`
and `categorize_transaction`. This changes the existing posting instead of recording a second payment. For split
categories, fees, dates, descriptions or corrections, use `update_transaction` with the exact `journal_entry` and
revision from inspection. It preserves import identities and rejects stale revisions, additional transactions,
directives, undeclared accounts, imbalance and failed balance assertions. Read again after every write.
`check_book` validates the result. Host administration is not a bookkeeping tool.

`import_transaction` can record a source-verified balance assertion with an optional
`balance` decimal string on a posting. The assertion is the account's balance in that
posting's currency **after** the transaction. Give that posting an explicit signed
`amount`, including `"0"` for a one-posting balance check. For example,
`{"account":"assets:bank:checking","amount":"0","currency":"USD","balance":"125.40"}`
records a check against $125.40 without moving money. The tool keeps the exact
source-prefixed `ext_id`; a failed hledger assertion rejects and rolls back the whole
import, so the same ID can be retried after the discrepancy is investigated. It never
changes an existing entry or adjusts the book to make an assertion pass. In a multi-file
book, the manual import remains included before the last-included assertion files.

`inspect_transactions` also returns `ext_id`, `ext_ids`, `raw_descriptor` and `postings` on each transaction.
`ext_id` is null when absent or ambiguous; `ext_ids` retains every parsed external-ID tag so ambiguity is visible.
The raw descriptor preserves commas from the statement comment and is null when absent, rather than substituting
the cleaned-up transaction description. Each posting has an `account` and `amounts`, an array of
`{"amount": "-0.00000001001", "currency": "BTC"}` objects. Amounts are exact decimal strings from hledger's CSV
print output; JSON print rounds beyond ten decimal places. An inferred posting can contain multiple currencies.
Posting `type` distinguishes regular and virtual postings, and `has_cost` / `has_balance_assertion` flag annotations.
Those annotations remain in the unchanged `journal_entry`; structured quantities are not a replacement-entry format.
An amountless posting has an empty `amounts` array. If hledger's exports cannot be joined safely, that transaction
has `postings: null` and a `postings_error` explanation, while its exact entry and the other transactions remain
available. Do not guess missing structured amounts. Successful structured output has `postings_error: null`.
Keep using the inspected entry and revision for edits, including manual entries without an external ID.

To enumerate a complete account, call `inspect_transactions(query="assets:wallet", limit=100)` and process
the returned page. While `has_more` is true, pass `offset=next_offset`, `expected_revision=revision` from the
first page and the same query. `total` counts all matches, and `returned` counts this page only. Later pages
require that revision; if a sync/edit changes it, restart at offset zero instead of continuing an incomplete
snapshot. Finish enumeration before writing, because writes invalidate the revision. Search is a literal,
case-insensitive substring across transaction headers, account paths, complete statement descriptors and
external IDs; it is not hledger query syntax. Pagination makes every match reachable without guessed keywords.

A discovery response can also carry advisory `discovery_feedback`; it never changes which rows match. `kind: "more_matches"`
marks a page with `has_more` true, where a transaction not shown may still exist. `kind: "combined_query"` marks a zero-row
query that joins a known account path or an ISO date with other text, and names `accounts`, `dates` and `text` so the
caller can query one at a time. Exact `ext_id` lookups never carry it.

For a known ID, use `inspect_transactions(ext_id="source:literal-id")` with query omitted. This exact filter never normalizes prefixes, punctuation or case; a missing ID gives zero matches. Keep the same filter and revision across pages.

When handing a known ID to the local model in chat, write it explicitly as `ext_id="source:reference"`. The evaluated local model can drop a source prefix from an unquoted natural-language ID; that lookup returns no matches and makes no edit. The quoted form passed the targeted replay. This is a model limitation, not identifier normalization by the API.

Both exact and substring inspection retain newest-first order. An empty exact lookup is a missing ID, not permission to edit a substring neighbour. Duplicate exact matches remain visible and cannot be edited through an ambiguous selector.

For import cleanup, `categorize_many(items, expected_revision, ensure_accounts=false)`
accepts 1–200 items keyed by exact `ext_id`, with `to_account` and optional `from_account`
(default `equity:unclassified`). Valid items commit together once. Inspect the JSON
`results`: `applied`, `skipped_already_satisfied`, `rejected` with a reason, or
`rolled_back` when validation undoes all proposed edits. Rejected items never change.
A rollback retains the original revision; successful writes return the new revision.
Duplicate IDs or a stale revision reject the request. There is no per-item approval step.

To create a destination while categorizing, pass `ensure_account=true` (default false).
The declaration and posting change commit together; failed edits leave no new category.
This creates only the account declaration, with no opening balance or additional transaction.

For imported entries, `categorize_transaction` and `update_transaction` accept the exact `ext_id` from inspection
instead of `transaction_id`. Omit the numeric selector (its default zero means absent); supplying both selectors
is an error. Manual entries without an external ID still use their inspected numeric ID. Both forms require a fresh
`expected_revision`; stable identity does not disable concurrency checks. Matching is literal and book-scoped, with
no trimming or case normalization. Missing IDs, duplicate matches and multiple external-ID tags on a target refuse
the write rather than choosing a transaction. Every provenance-tag occurrence is preserved during an edit.

To remove an incorrect transaction, inspect it and call `delete_transaction` with its ID and expected revision.
This removes the whole entry through the validated writer. Inspect again before the next removal because numeric
IDs shift. Generated and user-authored balance assertions cannot be deleted through this tool. A deleted source ID
is released for re-import only when no entry with that ID remains in the selected book. On API feeds, correct the
source before refreshing so the incorrect rows do not return.

Files in a manual or filedrop inbox are re-read on every sync, so tally records each row deleted from one. The next
sync does not write that row again while its file holds it with the date and amount it was first imported with, and **Deleted rows still in
the source** lists it until someone marks it reviewed. Change the row in the file to bring back a corrected version,
or restore it with `import_transaction` and the exact `ext_id`. A new row under a different ID with a deleted row's
date and amount is imported, because it may be a correction, and stays listed under **Matches a deleted row** until
it is deleted or marked reviewed. Rows that repeat a code are numbered by their order in the file, so a deleted row's
ID can come to hold another row that moved, which looks the same as a correction. Sync writes nothing under that ID and
**Deleted rows now hold other values** names it with both values. If it is a real correction, add it with
`import_transaction` and mark the warning reviewed; a row with a unique code still comes back on its own. Sync records
each row's code when it imports it. For a row imported before that, an ID such as `TX-2` counts as a position of `TX`
unless the file shows it is a code of its own, so `TX` may be held even if `TX-2` was always the bank's code. While the
file holds such a row, sync also books no opening balance or valuation adjustment for that account, and the account
shows any difference as unreconciled. A balance
derived from the files leaves deleted rows out; a `balances.csv` figure stands. These records live in the server
database: rebuilding the import index keeps them, but losing the database loses them. Rows deleted before this
feature have no record, so delete any that returned once more. A row imported before this feature has no record of
its source, so it stays deleted even if its file changes, and returns only through `import_transaction`.

A sync never changes a row it already imported. If a file later gives an imported row with the same ID a different
date or amount, sync doesn't apply the change and **Imported rows changed in the source** names the row with both
values, compared with what the file said at import. The account isn't called reconciled until someone checks the entry
and marks the warning reviewed. A later change to the same row warns again. A known row corrected to zero warns the
same way; new all-zero rows are still skipped. This doesn't cover description edits, rows imported before sources were
recorded, a file of only zero rows with no `balances.csv` (the run notes that it was skipped), or a row removed from its
file, because exports often cover a rolling window. A second file giving the same ID a different date or amount warns
the same way, in either name order, and the first file by name keeps supplying the row; identical rows across files
stay as they were. A row someone deleted stays held if the file that keeps supplying it is unchanged, even when a later
file differs. Rows that repeat a code are told apart by their order in the file, so the same rows in a different order,
in one file or between files, aren't reported. Any other difference is, and names each position that differs, even if
the values only shifted because a row was added or removed from that code. A row with no ID in the file gets an ID from
its date, amount and description, so editing it imports a new row beside the old one, and the balance check shows the
difference without naming the row.

Feed balance differences are reported as needing reconciliation; no balancing transaction is invented.

For an accidentally created account, choose **Delete account** on its page and type its full path in the red
confirmation form. The `delete_account` agent tool requires the same exact path in `account` and `confirm_account`.
Agents must double-check the book/path and obtain explicit confirmation of that account first. Only unused leaf
accounts can be deleted: any postings, balance checks or child accounts cause refusal, even at a zero balance.
Deletion removes its declaration, unused feed mapping and pending manual uploads, allowing the name to be reused.
Other books and feed credentials are unchanged. There is no in-app undo. See [deletion and recovery](docs/DELETION.md).

For onboarding, `list_feed_types` describes supported providers. The operator connects bank/credit-card/Bitcoin
feeds in the browser; agents must not collect credentials. Then `list_feeds` → `link_feed_account` assigns
discovered accounts to this book. `add_manual_account` → `preview_statement_import` → `commit_statement_import` covers statement CSVs;
`record_statement_balance` records observed balances without inventing reconciliation adjustments.
`rename_account` preserves feed mappings. Feed sync affects every linked book; dedicated agent
credentials remain instance-wide. No additional browser approval is required for authorized bookkeeping tool calls.

## Bitcoin prices

Bitcoin accounts show their BTC balance first, with a separate USD valuation. Use **Refresh Bitcoin price**
on the account page or under **Books → Currencies** to fetch the current
[Coinbase BTC/USD spot price](https://docs.cdp.coinbase.com/coinbase-app/track-apis/prices#get-spot-price).
No Coinbase account or API key is needed. Only a public price request leaves the server; no balances,
transactions, addresses or wallet credentials are sent.

Refreshes are explicit, not automatic. The displayed valuation uses the last saved price, with its date
shown beside the refresh control. Refresh again when you need a current quote. A failed request leaves the
saved price untouched; an account with an unpriced holding says **USD value unavailable** instead of
presenting a partial total as its value. Balance-check entries display the expected balance and explain
that no money moved; their full assertion remains visible in the transaction details.

For scripts using an operator or personal bearer token, `POST /v1/books/{book_id}/prices/BTC/refresh`
returns the decimal price as a string, USD quote currency, source, UTC retrieval time, journal files and
commit. `GET /v1/books/{book_id}/prices/BTC` reads the saved price without contacting the exchange.
Dedicated agent credentials retain their existing accounting-tool restriction; those tools use the
saved journal prices. Each refresh updates only the selected book. Quotes are appended as dated hledger
`P` directives with a Coinbase/retrieval-time comment, through the normal validated journal writer
(`prices.journal`, or the main journal for a single-file book). BTC transactions are unchanged. This
initial integration provides current BTC/USD quotes; historical backfill and other currencies are not included.

## People and passkeys

The shared `TALLY_API_TOKEN` runs the server. Everyone else signs in with a
passkey (Touch ID, Face ID, Windows Hello, a security key) and sees the same books:

1. Set `TALLY_PUBLIC_URL` to the address people open in a browser, e.g.
   `https://<machine>.<tailnet>.ts.net` behind `tailscale serve`. Browsers only
   offer passkeys on https (or `localhost`), and a passkey is bound to that origin.
2. Log in with the key → **People** (or `tally-server users invite <name>`), type
   a name, copy the invite link. It works once and expires after seven days.
3. They open the link, name their device, and create a passkey. Done: they are
   signed in for 90 days, can add a passkey on another device from **Settings**,
   and can connect their own agents from **Settings → Agent connections**. Existing personal API tokens remain supported.

Removing a person (People, or `tally-server users remove <name>`) ends their
sessions and tokens at once. Without `TALLY_PUBLIC_URL` everything works as
before with the shared key; the login page just says passkeys are off.

## Add tally to your home screen

Sign in at your server's HTTPS address, then choose **Add tally** on Activity or
**Settings → Add tally to this device**. The guide offers the browser's install
button when available, plus steps for iPhone/iPad, Android, and desktop browsers.
The login page also links to the guide. **Not now** dismisses the Activity invitation
in that browser; Settings remains available.

The home-screen icon opens tally in its own window. It still needs access to your
server and private network. If a previously visited installation cannot reach the
server, a reconnect screen offers **Try again**. Book pages, API responses and
credentials are never saved by the offline worker. See [installation behavior and
verification](docs/PWA.md).

## Deploying

See [deploy/TAILSCALE.md](deploy/TAILSCALE.md). In short: `docker compose -f deploy/compose.yml --env-file deploy/.env up -d`
with `tailscale serve` in front (or the port published on the Tailscale IP),
`/data` bind-mounted, `TALLY_PUBLIC_URL` set to the https address, and the agent
on your laptop pointed at the same `TALLY_URL`.

## Roadmap

Teller as a free second feed, a friendlier on-chain wallet setup than xpubs
(wallet-file import, hardware wallet exports), holdings → commodities,
categorization rules, GEPA re-run covering `refresh_account`.
MCP connections for other agents are available in Settings.
Shipped: Strike connector (native API, USD + BTC), filedrop connector (any CSV via hledger rules, statement balances, valuation adjustments), bitcoin on-chain connector (xpubs via your own Bitcoin Core node), manual accounts with an in-browser CSV import wizard, connecting SimpleFIN and Strike from the browser. Next: bitcoin wallet setup from the browser (a background rescan job).

### Rename an account

Open the account from Balances and choose **Rename account**. Enter the full new path, keeping its first segment
(for example, `assets:hsa` → `assets:health:family-hsa`). Descendants follow the rename. Existing destination
accounts, built-in accounting accounts, moves inside the same subtree, and running feed refreshes are refused.
The writer validates declarations, transactions and assertions with hledger and rolls back failed changes,
including manual metadata and sync-link changes. External feed IDs, manual inbox folder IDs, CSV/rules files,
and imported transaction IDs stay unchanged so the next refresh does not import history again. The manual
folder's `account.json` name and staged metadata are updated in place. Other books are untouched.

This handles tally's journal syntax. Journals using aliases, automatic/periodic transactions, `apply account`,
or includes outside the book directory are refused; unsupported rewrites fail without saving.

### Disconnecting and reconnecting feeds

On **Feeds**, the operator chooses **Disconnect feed**, reviews every affected book/account, and confirms.
Accounts and imported entries stay. Future refreshes stop, saved credentials/configuration are forgotten,
and the feed's generated balance checks are cleared in every book. Bitcoin Core wallets/descriptors are
untouched. This does not resolve earlier reconciliation mismatches.

**Disconnected feeds** keeps non-secret identity, affected account references and recent run history.
Reconnect there with fresh credentials for the same source; original feed ID/kind and previously written
account destinations remain binding. Review the discovered account mappings before refreshing. Reusing
that identity deduplicates stable source transaction IDs; a different upstream source or changed IDs can
still produce duplicates. Old removed feeds without saved metadata are not reconstructed.

If cleanup fails partway across books or while deleting a credential, Feeds shows **Retry disconnecting**.
Refreshes and assignment changes stay blocked, including after restart, until cleanup completes. Some
books may already have had their balance checks removed. Repair the reported server/filesystem problem
and retry; accounts and imported journal entries are retained throughout. CLI/API removal uses the same
lifecycle. Operators can inspect `GET /v1/connectors/{id}/disconnect`, then pass its token as
`impact_token` to `DELETE /v1/connectors/{id}` to reject a stale preview. The token is optional
for operator API clients; omitting it disconnects against the current state without a stale-preview check. Lifecycle metadata lives in
SQLite's additive `feed_retirements` table, so include the database in the normal coherent backup.

### Statement import tracking

Accepted statement uploads have a per-account workflow record: pending, processing, failed, completed,
completed with warnings, no transactions, or source changed. CSV/rules files remain in the manual inbox; the journal remains the only
source of accounting balances and transactions. Retrying a file token does not create another import event.
A repeated upload receives a separate event and filename; transaction deduplication still depends on the
existing exact source identities.

The file move is recoverable if interrupted between rules and CSV. A refresh claims the accepted files it
will read from a private input copy made under the manual-file lock, then releases that lock before parsing.
An upload accepted after that snapshot waits for another run. Status
comes from the destination book's actual result. A successfully read empty statement completes without
creating a zero opening balance. If accepted source bytes or rules are missing or changed before completion,
the event becomes **Source changed**, not failed: refreshes still read current retained files, so the original
upload's result cannot be verified. Upload and preview the revised statement to create a new tracked event;
retry cannot re-accept changed bytes under the original event. Warning labels refer to the shared refresh, and shared
run counts must not be presented as per-file totals. Startup detects abandoned import workers while holding
the same feed lock. Files without tracked upload events are listed as retained sources with no invented upload timestamps.

Authenticated human API clients can read `GET /v1/books/{book_id}/statement-imports?account={path}` and
retry `POST /v1/books/{book_id}/statement-imports/{id}/retry`. Existing agent statement tools keep their
signatures and shared-feed scope restrictions. Include `statement_imports` in the SQLite backup with the
inbox/rules and journals; the metadata contains workflow history and fingerprints, not ledger entries.

Feed warnings with affected IDs are grouped by cause and account in sync results
and the Feeds/Sync views. Groups report new members, members no longer reported,
and dates only when the feed supplies them. Undated Strike deposits remain undated;
reviewing their warning does not supply a settlement date or repair the opening balance.
`review_sync_warnings(run_id, group_key, expected_fingerprint)` marks the current
membership reviewed. It retains the IDs and changes only server metadata. New or
changed members become unreviewed; stale snapshots are refused. Legacy string
warnings remain readable. Scoped agents see and review only groups attributed to
their permitted books; global feed diagnostics stay in the unrestricted view.

For **dateless completed deposits**, `recover_strike_deposits` accepts a connection
ID, external account ID, the inspected book revision and an array such as
`[{"ext_id":"strike:deposit:<native-id>","settlement_date":"2026-01-15"}]`.
Copy native deposit IDs and documented settlement dates from the source; statement
reporting IDs are not interchangeable. Tally fetches the authenticated native
records to verify identity, currency, state and amount. It imports missing deposits
and reduces the generated opening balance by the same amount in one validated
writer batch. The linked balance at the saved statement date must remain unchanged.
Retries skip matching native entries; a changed date or amount stops for reconciliation.
A later sync uses those native IDs for deduplication and retires the missing-date caveat.

This recovery path requires an unmodified generated opening entry and a reconciled,
asserted account. It refuses missing/customized openings and dates before the
configured history start. It does not ingest arbitrary exports, recover reversed or
pending deposits, or infer send/exchange/payout identities. Broader statement
backfill requires a verified mapping to the API's native identities and settlement
dates; without that evidence, stop rather than importing under unrelated file IDs.
