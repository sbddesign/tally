---
name: tally-reports
description: "Answer balance, spending, income, debt and Bitcoin questions from connected tally books, including choosing the book, interpreting empty or zero-balance accounts, and distinguishing valuation from holdings."
---

Discover the installed tally tools and choose the intended book. In current MCP adapters, `list_books`
returns IDs and default flags; pass `book` explicitly when more than one book could fit. HTTP clients list
`GET /v1/books`, then use `/v1/books/{book_id}/tools`. Never combine household and business books silently.

Use the most specific read tool:

| User asks | Tool |
|---|---|
| What accounts/categories exist? | `list_accounts` |
| Balance of a named account | `account_balance` |
| Net worth / equity | `net_worth` |
| Debts, card balances, amount owed | `total_debt` |
| Bitcoin held and USD valuation | `bitcoin_holdings` |
| Spending by category | `spending_by_category` |
| Income and net savings | `income_summary` |
| Trends by month | `monthly_summary` |
| Find a merchant/payment | `search_transactions` |
| Recent entries | `recent_transactions` |
| Potential duplicates/unusual entries | `find_unusual_transactions` |
| Exact entries before an edit | `inspect_transactions` |

Use `current_date` and explicit period arguments for relative-date questions. Report the period and copy
figures from tool results; never substitute sample data or remembered household balances. An unusual-entry
heuristic identifies a candidate to investigate, not proof of fraud or a duplicate to remove.

`list_accounts` includes declared accounts that have no postings and accounts whose activity nets to zero.
An account's presence or zero balance does not prove transaction activity. Use a transaction read for
questions about whether it has ever been used. A drained BTC account can retain BTC as its displayed commodity.
Full account paths and partial names in `account_balance` are literal and case-insensitive, not regex queries;
partial paths such as `bank:checking` match complete path segments. Descendants are included.

BTC holdings are native units; USD is a separate valuation based on the saved quote and date. An unavailable
quote is not a zero-value asset. Do not add unlike commodities. A balance-check entry records an expectation
without moving money; seeing the entry is not proof its assertion passed. `check_book` verifies assertions.

A failed/unauthorized/revoked tool response is not an empty ledger. Refresh discovery if a capability is missing;
report the specific error and which figures remain unverified. Keep answers grounded in the selected book's
returned state, and distinguish a queued refresh from newly verified data.
