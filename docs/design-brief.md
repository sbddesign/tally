# tally web UI — design overhaul brief

Status: **built** (2026-08-22; confirmed with "build"). Product truth lives in `PRODUCT.md`; this brief is the strategy
for the web UI surface. `DESIGN.md` records the tokens and components as actually built. Open decisions in §7 remain
open; the build's interim choices for them are noted in `DESIGN.md`.

## 1. Job and audience

- **Mode: Operate.** The visitor is completing a task, mostly "understand the household's money in thirty seconds".
- **Two readers, one set of books.** The non-technical household member on a phone is the bar every screen must pass;
  the operator's density (feeds, runs, reconciliation, journal internals) is added only after that bar is met.
- **Scenes:** phone quick check over the tailnet · laptop monthly review · after a sync / when something breaks ·
  a second person browsing alone.
- **The UI looks; the agent does.** Read-only apart from feed administration. No categorizing, editing, or chat in the
  browser now; navigation leaves a slot for a future "Ask" surface.

## 2. Outcome and proof

- **First question answered in five seconds: "what did we spend and earn lately?"** Confirmed shape: a compact period
  summary (in / out / net) over a human-readable activity feed, categories one tap away.
- **Second question: "is anything waiting on me?"** Uncategorized transactions, bank/ledger mismatches, failed or
  stale feeds appear as a short actionable list. A healthy household is quiet.
- **Proof is the ledger itself.** Every figure can be traced to hledger: postings, full account paths, sync id, commit.
  Progressive disclosure, never hidden, never leading.
- Success: the household member answers the first question unaided on a phone and trusts it; the operator maps a new
  bank account and watches a refresh complete without the CLI.

## 3. Selected direction

**The category standard, executed at Copilot Money's craft level.** Chosen by the owner over three proposed worlds;
recorded in `PRODUCT.md › Brand Commitments`. This is a commitment to convention done impeccably, not a compromise:

- **Visual authority:** the incumbent stylesheet is evidence of the subject, not authority. The new world is a
  restrained, mobile-first personal-finance app: neutral surfaces, one accent for actions and selection, a soft
  per-category color system as *data* color, generous type, rounded-but-not-bubbly controls, polished motion.
- **Structural thesis:** one scrolling column on the phone, the same column with a side rail on desktop. Summary →
  attention → activity. Detail is a disclosure, not a page.
- **Sequence on the home screen:** period switcher · in / out / net strip · "needs attention" list (only when
  non-empty) · activity feed (merchant, category, amount) · "Categories" link-through.
- **Focal moment:** the transaction row opening into its detail sheet — plain English on the row, the full hledger
  truth (postings, paths, `ext_id`, run, commit) in the sheet. This is the product's mechanism made visible.
- **Implementation consequence:** stays FastAPI + Jinja2 + htmx with one hand-written stylesheet; adds a self-hosted
  UI typeface, a small amount of vanilla JS (sheet open/close, period control), inline SVG for bars; no chart library,
  no bundler. New server routes are needed (see §7).

## 4. Scope and boundaries

**In scope (web UI only):**

| Surface | Today | Becomes |
|---|---|---|
| Login | token form | same form, same calm, styled to the new world; explains in one line what the token is |
| Overview `/` | net-worth strip, flat table of every account path, 20 raw transactions | **Activity (home):** period summary, attention list, activity feed, categories link |
| *(new)* Categories | — | spending (and income) by category for the period, fixed-scale bars, tap → filtered activity |
| Account `/accounts/{path}` | sub-balance table + transactions | **Account:** friendly name + path on demand, balance, sub-accounts as a list, activity with period control |
| *(new)* Balances | buried in overview | **Balances:** net worth, assets, liabilities, grouped accounts with friendly names; BTC/brokerage valued in USD with the native amount shown |
| Connectors `/connectors` + Sync `/sync` | two pages, 11-column run table | **Feeds:** one page — connector status, refresh with visible progress, external-account rows with reconciliation state, inline mapping editor, run history as a disclosure |
| *(new)* Books | footer line | **Books:** the journal on disk, include files, commodities & prices, last commit, hledger version — the honest-about-the-machinery page |
| *(new)* Transaction detail | — | sheet/partial: date, full description & memo, postings with full paths and amounts, tags (`ext_id`, connector), run #, commit, link to each account |

**Untouched:** the `/v1` API, tool names and docstrings, the agent, the TUI, the read-only boundary, URL structure
for existing pages (`/accounts/{path}` keeps working). *(Added after this brief, 2026-09-05: passkey sign-in with an
invite page, a Settings page per person and a People page for the operator; the token form survives inside a
disclosure on Login.)*

**Anti-goals:** no categorization or editing in the browser · no chat (reserve the nav slot, label it nothing yet) ·
no dashboards of KPI cards · no charts that need a JS library · no hledger syntax as a default label anywhere · no
per-person views of the books (people exist since 2026-09-05, but everyone sees the same books) · no invented merchant
cleaning beyond what the data supports.

## 5. States and ranges

- **Ledger size:** fresh `init` (no postings, no connectors) → sample journal (~15 accounts, ~250 transactions, BTC
  prices) → a real household (thousands of transactions; lists cap at 500 newest, say so).
- **Attention:** 0 items (section absent) · 1–5 · hundreds of uncategorized after a first import (count + link, never a
  wall).
- **Transactions:** 2-posting simple · multi-posting splits · non-USD amounts (`0.015 BTC`) · long bank memos · same-day
  duplicates with different `ext_id` · future-dated entries · opening-balance entries.
- **Accounts:** deep paths (`assets:bank:ally-checking`) · accounts with sub-accounts · declared-but-empty accounts ·
  `equity:unclassified` shown as "Uncategorized".
- **Feeds:** no connectors registered (teach the CLI step) · connector without secret · discovered-but-unmapped accounts
  · run queued / running (2 s polling, progress visible) / done / done with caveats (amber) / failed with error · budget exhausted (Refresh disabled
  with the reason) · reconciled / needs reconciliation with delta · dry runs.
- **Periods:** this month · last month · last 3 months · this year · last year · all time · explicit `2026-07`.
- **Environment:** light and dark (OS preference) · reduced motion · 360 px phone → 1440 px desktop · keyboard only ·
  cookie expired mid-session (htmx 401 → redirect already handled; keep it).
- **Loading:** period change and refresh use skeleton rows or a progress rule, never a centered spinner.

## 6. Interaction and layout (intent, not CSS)

- **Hierarchy:** the period and the net figure are the largest things on the home screen; merchant names outrank
  categories outrank dates; amounts are right-aligned tabular figures with explicit sign and a color that is
  redundant with the sign (spend neutral ink, income accent/green, never red for ordinary spending).
- **Plain English first:** display names derive from the account path (`ally-checking` → "Ally Checking",
  `expenses:utilities:electric` → "Electric" under "Utilities"); the path itself is one disclosure away (detail sheet,
  account header subtitle, tooltip on desktop).
- **Navigation:** top bar on phone (brand + current section, tabs beneath or a bottom tab bar: Activity · Balances ·
  Feeds · Books); side rail on desktop. Active section is unmistakable. Log out lives in the rail/menu, not the header.
- **Disclosure pattern:** rows expand or open a sheet (`<dialog>` or an htmx-swapped panel); the sheet is the one place
  technical detail lives. Same pattern for transaction detail, account path, mapping editor, run details.
- **Feeds:** connector block with name, institution count, last-sync relative time, status chip, Refresh; running state
  replaces the button with a progress rule and counts; each external account is a row with bank balance, ledger
  account (friendly + path), reconciliation chip; "Map / change" opens the inline editor (declared-account select,
  new-account input, assert balance, history from).
- **Feedback:** every htmx action has request, success, and error states in place; errors are sentences, not codes.
- **Motion:** 150–250 ms; sheet slide/fade, row expand, chip state change, htmx swaps with view transitions where
  supported; nothing decorative; all disabled under reduced motion.
- **Responsive:** structural, not fluid: single column → column + rail; tables become stacked rows under ~640 px;
  the activity row never wraps its amount.
- **Empty states teach:** "No bank feeds yet — connect one" (with the button, for the operator) on Feeds; "Nothing to
  categorize" on Activity's attention area simply disappears.

## 7. Constraints and open decisions

**Binding constraints**

- Stack: FastAPI + Jinja2 + htmx, one stylesheet, small vanilla JS, self-hosted font; no build step (`PRODUCT.md › Stack`).
- Accessibility: WCAG AA contrast in both themes, full keyboard operation, visible focus, `prefers-reduced-motion`,
  tabular numerals, sign + color redundancy, semantic tables/lists, sheets with focus trapping and Escape.
- Every number is hledger's: no client-side arithmetic that could disagree with the server; summaries computed by
  `Ledger` on the server.
- No deployment-specific strings in templates or copy.
- Tool contract untouched: the UI may add server routes but must not change `tally_core/tools.py`.

**Server work the design implies (for the build plan, not for shape):** a display-name helper for account paths; a
period summary endpoint/route (income vs expenses for a period); a categories route; a transaction-detail partial
addressed by (date, index) or `ext_id`; a Books route exposing journal path, includes, commodities, prices, last
commit; merging sync history into the Feeds page; friendly relative timestamps.

**Open decisions (not to be invented by the builder):**

1. **Source of display names.** Leaf-segment derivation is the proposed first step; a declared-name mechanism in
   `accounts.journal` (e.g. a comment tag) is a product change to decide separately.
2. **Typeface.** A workhorse UI sans with true tabular figures, self-hosted. Decide in the build, record in `DESIGN.md`.
3. **Category color assignment.** Deterministic by top-level category (groceries, dining, housing…) vs. declared.
4. **Merchant display.** Use the journal description as-is, or apply light cleanup (case, trailing memo noise)?
   Any cleanup must be visibly reversible in the detail sheet.
5. **Name of the future agent slot** in navigation ("Ask"?) — leave unlabeled until it exists.
6. **Phone navigation:** bottom tab bar vs. top tabs. Either is canon; pick by testing with the sample data at 360 px.
