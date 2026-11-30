# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Stack

Existing: FastAPI + Jinja2 server-rendered pages, htmx partials, one hand-written stylesheet, no JS framework, no build
step (`packages/tally-server/src/tally_server/ui/`). For the design overhaul the envelope was **delegated** (2026-08-22)
and resolved as: keep the server-rendered Jinja2 + htmx architecture and hand-written CSS; self-hosted font files and
small vanilla JS are allowed; no Tailwind/bundler/SPA. Reason: the server already serves static files over the tailnet,
deploys as one Docker image, and must keep working for an operator who will not run a frontend toolchain.

## Users

**Primary: the household.** Stephen (operator: technical, hledger-fluent, runs the server, claims connectors, uses the
agent from the TUI) and a household member who shares the same books, is not technical, and must never need to know what
hledger, a journal, or a posting is. Multiple named books, shared by two kinds of reader.

Situations the web UI is actually opened in (all confirmed):

- **Phone, 30-second check** over the tailnet: "what did we spend this week?" Mobile is first-class, not a fallback.
- **Laptop, monthly review**: sitting down to look through categories, reconcile, tidy up. Density is welcome here.
- **After a sync or when something breaks**: confirm a feed refreshed, fix an account mapping, see why a run failed.
- **A second person browsing alone**: understanding the household's money without asking the operator.

The household remains the browser usability bar. As of 2026-09-19 (#86), the alpha also targets invited technical
self-hosters, starting with NixOS on x86_64-linux. Versioned installation and recovery documentation must let an
operator deploy without a developer checkout or private infrastructure configuration.

## Product Purpose

tally is a private, self-hosted accounting engine. Bank feeds become entries in a plain-text hledger journal; a local
model (Ollama on the operator's laptop) keeps the books through the server's tool API; the web UI is the household's
window onto the result and the operator's place to manage feeds.

**The web UI's job (confirmed): glance + admin. The agent does the work.** The browser shows the state of the books and
manages feeds; categorization and bookkeeping edits stay with the agent. The UI stays read-only apart from book management and feed
administration: mapping external accounts, triggering a refresh, and (since 2026-09-05) creating accounts the household
keeps by hand and importing statements into them, which the sync service turns into journal entries like any feed.
Since 2026-09-06, the browser also lists, creates and renames books, assigns external accounts to a destination book, and manages individually revocable agent connections.

**The first question it must answer, within five seconds: "what did we spend and earn lately?"** The confirmed shape is a
compact period summary (in / out / net) over a human-readable recent-activity feed, with categories one tap away. Net
worth and account balances are secondary. Success: the household member answers that question on a phone without help,
trusts the numbers, and can see when something needs attention; the operator handles routine feed admin without the CLI.

## Positioning

Four claims a neighbour (Firefly III, Actual, Monarch, Lunch Money, hledger-web/Paisa) cannot truthfully make together:

1. **Your books are plain text you own.** Every number on screen is hledger's answer over git-tracked journal files.
   There is no second store of financial data to export from or migrate away from.
2. **Choose the agent that keeps your books.** The built-in agent runs locally against Ollama. Household members can also connect their own MCP or HTTP agents with separate revocable credentials; cloud models may receive the data those agents read (confirmed 2026-09-06).
3. **Private by construction.** Reachable over Tailscale only, a shared key or a passkey on every request, nothing
   leaves the house in the built-in local-model workflow. Connecting an external agent is an explicit choice about where its tool results go.
4. **Agent-first.** Every action is an API tool (`/v1/tools/{name}`); the UI is a view over the same truth any local
   agent can drive (TUI, MCP, or HTTP).

## Operating Context

- **Ledger**: a separate hledger journal directory for each book on the server (`main.journal` with explicit includes, `accounts.journal`,
  `prices.journal`, `manual/YYYY-MM.journal`, `imports/<connector>/YYYY-MM.journal`, regenerated
  `imports/<connector>/assertions.journal`), git-committed on every write. All writes go through `JournalWriter`
  (lock → write → `hledger check` → rollback → git). SQLite holds only rebuildable sync state.
- **Feeds**: connectors (SimpleFIN Bridge, Strike, bitcoin on-chain via the user's Bitcoin Core node; recorded
  fixtures in the repo) pull balances and transactions.
  Imports are append-only with an `ext_id` tag; new transactions default to `equity:unclassified` until recategorized.
  Explicit filedrop rules and the agent's `import_transaction` tool can split fees and principal into separate postings
  in one balanced transaction (2026-09-07, #54); the wallet retains its full net movement, including fees. The
  first sync writes an opening balance; each run regenerates balance assertions; accounts whose bank and ledger balances
  disagree are flagged **needs reconciliation** with the delta, never silently adjusted. Runs have a daily request budget,
  a status (queued / running / done / failed), counts (new / skipped / pending / requests), a window, and a git SHA.
- **Agent**: DSPy/GEPA agent on the laptop against Ollama (`gemma4:e4b-it-qat`), spoken to through the Rust TUI.
  Its accounting tools define the questions the product answers: list accounts, account balance, net worth, total debt, bitcoin
  holdings, spending by category, income summary, search / recent / unusual transactions, monthly summary, add
  transaction, create an account or category explicitly, import a transaction with multiple postings and an external ID, refresh account, current date.
  The agent has no hledger binary and no internet.
- **Feed credentials**: SimpleFIN and Strike are connected from **Feeds → Connect a feed** by the operator (the
  shared key), who pastes the setup token or API key once; the server stores it as a 0600 file under
  `$TALLY_SECRETS_DIR`, never displays it, and starts the discovery run. The same card re-keys or removes a feed.
  The threat model is unchanged: the session that connects a feed already authorizes journal writes. The CLI does
  the same (`tally-server simplefin claim`, `connectors add`, `connectors remove`) for headless setups.
- **Operator CLI**: `tally-server init | serve | simplefin claim | bitcoin add | sync run | sync rebuild-index |
  connectors add/remove`. `bitcoin add` and the browser's Bitcoin connection form share wallet validation and setup:
  an xpub (or several, for multisig) and the user's Bitcoin Core node create a watch-only wallet. The browser runs
  the rescan as a background job with progress and resume on Feeds; the CLI waits for completion.
- **Access**: operator, person, and agent principals. The shared API token is the *operator*: it runs the
  server, invites people by name (one-time link, seven days) and removes them; in the browser it is pasted once at
  `/login` (cookie for a year). Everyone else is a *person* who signs in with a passkey made from their invite link
  (session for 90 days) and can create dedicated agent credentials from **Settings → Agent connections**. Members manage their own connections; the operator can revoke any. Agent credentials use accounting tools, book administration, and existing-feed linking/refresh. Agents cannot manage any credentials, users or other agents, including financial feed setup/re-key/removal and Bitcoin setup/resume, even when their credential was minted by the operator (owner clarification, #65, 2026-09-07). Agents cannot outrank their owner. Personal API tokens remain supported for existing clients. Everyone sees the same
  books and can do the same things; the operator-only browser surfaces are **People** and, on Feeds, connecting, re-keying
  and removing a feed (a credential reaches bank data). Passkeys need `TALLY_PUBLIC_URL` (https); without it the
  shared key still works everywhere.
- **Today's UI** (evidence of the subject, not authority over the redesign): Overview (net worth / assets / liabilities
  stat strip, "awaiting categorization" callout, every account balance as a flat table of hledger paths, newest 20
  transactions with raw postings), Account page (sub-balances, period selector, transaction table), Connectors (one card
  per connector: facts, run status with polling, external-account mapping table with an inline map/ignore/unmap form),
  Sync history (11-column run table), Login.

## Capabilities and Constraints

**Complete agent bookkeeping (2026-09-07, #65):** authenticated tool clients can inspect exact transaction entries,
categorize existing postings, edit balanced entries with multiple inputs/outputs, rename accounts with their feed
mappings, create manual accounts, preview/import statements, record statement balances, link/refresh existing
feeds, update valuations, and create/rename books. Credential-bearing feed/wallet setup, re-key and removal remain
operator-only human workflows and are absent from the tools API. These use existing services;
agents remain separately revocable principals. Feed operations affect every linked book. Edits apply immediately
through JournalWriter and reject stale revisions, unbalanced results, changed import identities and external files.
Categorization changes the existing posting, never adds a second cash movement. Generated assertions remain owned by
feed/statement workflows. Bulk deletion, arbitrary journal directives and host/identity administration are outside
the bookkeeping editing API. Tool calls cannot bypass the People or credential-management boundaries.

**Bitcoin valuation (2026-09-07):** BTC is the primary balance of a Bitcoin account; USD is a separate
valuation using a saved journal price. The account and Books pages offer an explicit Coinbase BTC/USD
spot-price refresh, with no exchange credentials required. It writes only a price directive to the selected
book through JournalWriter and preserves BTC-denominated transactions. The saved quote date remains visible.
When the daily scheduler is enabled, the server also refreshes books with non-zero BTC holdings once daily,
with the manual button available on demand (2026-09-07). Accounts with unpriced holdings show that USD value is unavailable.
Balance-check rows show the expected balance and say no money moved, without implying an assertion has passed.

**Confirmed functionality the redesign must keep:** period summaries and balances in the base commodity (USD) with
non-USD commodities (BTC, with monthly prices) valued in base where needed; per-account transaction lists filtered by a
natural-language period (`this month`, `last 3 months`, `2026-07`, …, resolved server-side); the unclassified queue;
connector status, run history, reconciliation flags; external → ledger account mapping including declaring a new
account, "assert balance", and "history from" date; triggering a refresh and watching it complete (2-second polling);
log in / log out.

**Terminology (confirmed): plain English first, hledger path on demand.** Screens say "Ally Checking", "Groceries",
"Uncategorized"; the full account path (`assets:bank:ally-checking`, `equity:unclassified`) is available in a detail or
expanded view, never the lead label. Amounts are money to the household ("$42.18 at Costco"), double-entry to the
operator.

**Feed vocabulary (owner requirement, #160): a feed is described in its own kind's words.** A Bitcoin wallet is a
"wallet" whose balance is "in the wallet", and it is never called a bank. Bank wording ("At the bank", "Bank memo")
belongs to bank feeds only. Strike reads "At Strike", and manual and file sources read "On the statement". Text that
covers several kinds at once uses neutral words ("accounts not linked yet", "No feeds yet"). The map lives in
`tally_server/sync/vocabulary.py`, and every new connector kind gets an entry there.

**Technical detail that must remain reachable (all four confirmed), progressively disclosed rather than hidden:**

1. raw postings and full account paths for any transaction;
2. sync provenance: `ext_id`, run number, git commit SHA, request budget;
3. reconciliation math: the balance the feed reports, ledger balance, delta, as-of date;
4. journal paths and hledger internals: where files live, commodities and prices, the fact that hledger is underneath.

**Read-only boundary (confirmed):** no categorization, transaction editing, or transaction entry in the browser. The writes the web
UI performs include book creation and renaming, plus feed administration: connector link changes, starting a sync, creating a manual account (declares it and
gives it a folder on the built-in `manual` filedrop feed), importing a CSV into it (column mapping saved as an hledger
rules file, previewed through hledger, then imported by a sync) and recording a statement balance. Feed imports and refreshes go through
the same sync service the API uses; the journal is only ever written by the sync engine and `accounts.journal` declarations.

**Book context (shipped 2026-09-06):** application URLs use `/b/{book_id}/...`. A labeled native selector stays
visible in the desktop rail and phone header. Switching preserves the top-level section and current period; account
details, transaction details and standalone forms return to the destination book’s Activity overview. The selector
and book-list links warn before discarding unsaved input. Books lists all books, offers create and rename forms,
and shows journal details for the selected book. Connections are shared across books: account mappings identify
their destination book, and refreshing a connection updates every book with an account assigned to it.

**Roadmap the information architecture must not preclude (all confirmed as intended):**

- multiple connectors per household, including manual file imports (shipped: Strike, the filedrop connector, and manual
  accounts with an in-browser import wizard for Venmo/Apple Cash/HSA/401(k) statements; still open: Teller, and
  connecting SimpleFIN/Strike from the browser instead of the CLI);
- holdings and commodities: BTC and brokerage positions with price history inside balances and net worth;
- categorization rules (merchant → category) that the agent or the operator maintains and the UI will show;
- an agent chat / MCP surface inside the web UI eventually: leave room in navigation, do not build it now.

**Explicitly undecided (record, do not invent):**

- the source of display names: derived from the leaf segment of the account path, or declared metadata in
  `accounts.journal`; the product has no display-name mechanism today;
- whether a logo or wordmark will exist; none does;
- how far a person's identity goes: today their name appears only in the rail foot and on Settings (decided
  2026-09-05 with passkey sign-in); per-person views, attribution of writes, and roles remain undecided.

**Hard constraints from the codebase:** tool names, argument names and docstrings in `tally_core/tools.py` are a prompt
contract; the UI must not require changes to them. No deployment-specific names, hostnames, IPs or tokens may appear
in templates, copy, or examples. hledger must remain the only source of balances and transactions.

## Brand Commitments

The product is named **tally** (written lowercase everywhere in the repo and UI today). No logo, wordmark, palette,
typeface or tagline exists. The owner declined to make anything binding yet, casing included; nothing here constrains
identity beyond the name.

**Standing visual preference (chosen 2026-08-22, direction round seed `ef88f261`): the category standard, played
straight.** tally's interface should look like a well-made personal-finance app, not a novel visual world. The craft
bar is **Copilot Money**: mobile-first, generous type, soft per-category color, polished motion and empty states,
plain language. Execute that convention at full fidelity; do not smuggle in an editorial, terminal, or skeuomorphic
identity. (Offered and declined in that round: an annual-report/financial-statement world, a bank-statement world, a
step-sequencer timeline.)

## Evidence on Hand

- `packages/tally-core/src/tally_core/fixtures/sample.journal`: a realistic synthetic household ledger — checking,
  savings, bitcoin (exchange + cold storage), a home, a mortgage and auto loan, a credit card, salary and a tax refund,
  expense categories (groceries, dining, subscriptions, utilities:electric, transportation:fuel, interest, household,
  entertainment, travel, electronics), `$` and `BTC` commodities with monthly BTC prices for 2026. Use it for design
  data; label it synthetic where a viewer could mistake it for real.
- Recorded SimpleFIN fixtures under `packages/tally-connectors` for realistic external-account names and balances.
- README and `PROTOCOL.md` for accurate copy about how the system works.
- **Absent, never to be fabricated:** testimonials, customers, press, benchmarks, pricing, comparisons with named
  competitors presented as fact, and any real household financial data or deployment details.

## Product Principles

**Navigation responsiveness (2026-09-08, issue #63):** preserve the existing Jinja/htmx deployment while reducing
repeated ledger work. Derived browser read results may be cached in bounded process memory, keyed to the book's
journal/include contents and date; edits, imports, declarations and price changes invalidate the next read.
Complex dependencies bypass the cache. The journal stays authoritative; authentication and current feed status
are read on each request. Compare small and large synthetic books and measure browser/server time separately.

1. **Lead with the household's question; keep the ledger one tap away.** Plain-English labels and money-shaped
   answers first; postings, paths, SHAs and deltas are always reachable and never the opening line.
2. **Every number is hledger's number.** The UI never computes a figure the journal could disagree with; when it shows
   an "as of" or a provenance, that is the journal's, and it can be traced back.
3. **The browser looks; the agent does.** Read-only window plus book and feed administration. New write paths belong in the
   tool contract first, and a future chat surface needs a place to land, not a rebuild.
4. **Attention is earned by exceptions.** Uncategorized transactions, bank/ledger mismatches, failed or stale feeds
   surface as a short, actionable list; a healthy household is quiet.
5. **It works on a phone, for someone who didn't set it up.** The thirty-second mobile check by the non-technical
   household member is the bar every screen must pass before any operator density is added.

## Accessibility & Inclusion

Standard bar, confirmed: WCAG AA contrast, fully keyboard-operable, honors OS light/dark preference and reduced motion,
tabular numerals and sign/color redundancy for amounts. No specific household needs were identified.

**Account rename (2026-09-07, issue #44):** the account page may rename an account path and its descendants
within the same account type. This extends the browser administration boundary to correcting account names.
Journal declarations, postings and assertions change through JournalWriter, with hledger validation and rollback;
links, written destinations and manual account metadata follow. Feed IDs and inbox folder IDs remain stable to
preserve import deduplication. The UI continues to derive its display name from the path's final segment.

**Home-screen access (2026-09-07, issue #46):** the household can add tally from a dismissible Activity invitation or the login/Settings installation guide. It opens in its own window with the existing tally icon and usual sign-in. Installation is optional; private-network/server access remains necessary. A generic reconnect screen handles later offline launches without saving books or credentials for offline use.

**Explicit deletions (2026-09-08, #74–75):** agents may remove one explicitly identified incorrect transaction
using its inspected ID and book revision. Each next removal requires fresh inspection. The writer validates the
result, releases absent import IDs for corrected re-import and refreshes feed assertions/reconciliation without
inventing adjustments. Assertion entries remain protected. The browser and agents may delete unused leaf accounts
after exact-path confirmation; accounts with any postings or children are refused. Unused feed mappings and pending
manual uploads are removed so the name can be reused. Agent skills require explicit user confirmation of the account.

**Deleted statement rows (2026-11-03, #174):** uploaded files stay in the inbox and are re-read on every sync, so
deleting a row from a file feed records it. The next sync does not write that row again while the file holds it
unchanged, and warns until someone reviews it. A row whose date or amount changed from what was imported is the
corrected re-import and comes back. A row imported before that was recorded has no such evidence, so it stays deleted
until it is restored explicitly. A new source ID with a deleted row's date and amount is imported, because it may be a correction, and stays
flagged until it is deleted or reviewed. API feeds are unchanged: they can re-import a deleted source ID.

**Local deletion confirmation (2026-09-08, owner approved):** CLI chat, one-shot questions and TUI tool calls
require separate human confirmation before sending either deletion tool. Show the exact book and target;
transaction confirmation shows the inspected entry and revision. Decline, close and missing interactive approval
send no deletion request. TUI approval expires after two minutes and cannot be reused or transferred between books.
External MCP/HTTP approval policy remains with the host; the journal remains the source of truth.
This extends the earlier browser and bookkeeping boundaries only for these two operations.

**Feed disconnection (2026-09-19, #85):** the operator reviews affected accounts across all books before
stopping a feed. Disconnection removes its credential, secret-bearing config and generated balance checks;
accounts, imported transactions, source identities, written destinations and run history remain. A collapsed
Disconnected feeds section offers history and reconnect with the original feed ID and kind. Bitcoin Core
wallets are never deleted. Incomplete cleanup stays visible, blocks refresh/assignment/reconnection and can
be retried after restart. Historical mismatch labels describe the last known check, not a resolved mismatch.

**Account statement imports (2026-09-19, owner approved):** CSV upload, preview, submission and import history
belong to the account kept by hand. Source files remain available for later processing; upload acceptance and
import completion are distinct. History records repeated submissions separately while matching transaction
identities are imported once, and legacy retained sources have an unknown original result. Pending and failed
imports offer details and retry. Statement refreshes can cover retained files and recorded balances across
accounts and books, so their counts and warnings are labeled as shared. Feeds omits the built-in manual card
and keeps custom filedrop controls under File sources · advanced. Categorization and posting corrections remain
agent work. Sources: `ui/routes.py` and the account/import/feed templates under
`packages/tally-server/src/tally_server/` (see `DESIGN.md#account-statement-imports`).
