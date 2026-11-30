# Imports with fee splits

The wallet posting is the export's **net movement, including fees**. The counter gets the principal;
fee expense accounts get the fee amounts. Incoming payments can also have positive expense legs:
a net receipt of 997 sats with a 3 sat fee balances against -1000 sats of income/principal.

## Agent / MCP / HTTP

Call `import_transaction` with one transaction per source row. Use full account names and decimal strings,
not floating-point JSON numbers. `currency` defaults to USD; BTC, sat/sats and msat/msats normalize to BTC.
BTC amounts retain up to 11 decimal places (one millisatoshi); smaller values are rejected, never rounded.
Omit `amount` from at most one posting to compute its balancing amount in the specified currency.
Explicit amounts must sum to exactly zero per currency. Declare all accounts first in multi-file books.
Agents can do this directly with `add_account` over MCP or HTTP, using the same agent credential:

`POST /v1/books/{book_id}/tools/add_account` with `{"account":"assets:phoenix"}`.
Repeat for `expenses:fees:lightning` and `expenses:tips` before the example below. Repeated calls with the
same path succeed without another declaration. See [account creation](ACCOUNT_CREATION.md).

`POST /v1/books/{book_id}/tools/import_transaction`:

```json
{
  "date": "2026-08-01",
  "description": "Tip of 1000 sats",
  "ext_id": "phoenix:wallet:tip-1",
  "postings": [
    {"account": "assets:phoenix", "amount": "-1008000", "currency": "msat"},
    {"account": "expenses:fees:lightning", "amount": "8000", "currency": "msat"},
    {"account": "expenses:tips", "currency": "BTC"}
  ]
}
```

The external ID is required and scoped to the book. Keep it stable and prefix it with the source.
For interoperability with filedrop, use `connector_id:folder_id:source_code`, such as the example above.
The tool checks the journal under the write lock: a retry returns `Already imported` without another write,
even if the supplied details differ. A corrected transaction needs an explicit journal repair.
An import racing a filedrop sync may make that sync fail with a retry message; retrying recovers the ID.

The tool supports any number of recipients up to 100 postings, with fees optional. It accepts ordinary
postings only, without cost annotations, virtual postings, balance assertions or embedded journal syntax.
The original `add_transaction` tool remains available for simple transfers.

## Filedrop rules

Use hledger's `accountN` / `amountN` rules for every desired leg. `account1` identifies the wallet and is
remapped to the folder's linked ledger account. Other accounts remain as written in the rules; hledger's
default `income:unknown` / `expenses:unknown` become `equity:unclassified` as before. Only account1 may target
the mapped wallet. A wallet must have one currency, matching `account.json` / `balances.csv` when supplied.
When neither specifies a currency, an explicit CSV wallet commodity supplies it; otherwise the default is USD.

For fractional-satoshi Bitcoin amounts, express CSV columns and rules in **sat or msat**, not BTC.
hledger's JSON output rounds beyond 10 decimal places, including its decimal mantissa. Filedrop rejects
every quantity reported with 10 or more places, even zero, because it cannot tell whether digits were lost.
This also rejects exact 10-place BTC values; convert the source columns to sat/msat without rounding.
The structured agent/HTTP/MCP tool above accepts BTC directly through 11 places.

This **synthetic Phoenix-shaped CSV** illustrates the mapping; match the field positions/date format to
your export. `net_msat` already includes both fees. Use the source's stable transaction ID as `code`.

```csv
date,description,net_msat,service_fee_msat,mining_fee_sat,id
2026-08-01,Tip of 1000 sats,-1008000,8000,0,tip-1
2026-08-02,Swap out,-2001000,1000,1,swap-1
```

```text
skip 1
fields date, description, net_msat, service_fee_msat, mining_fee_sat, id
decimal-mark .
account1 assets:filedrop
amount1 %net_msat msat
account2 equity:unclassified
account3 expenses:fees:lightning
amount3 %service_fee_msat msat
account4 expenses:fees:mining
amount4 %mining_fee_sat sat
code %id
```

hledger computes account2 from the remaining postings. Tally converts sat and msat quantities with decimal
arithmetic, combines entries for the same account/currency, and validates the resulting BTC transaction.
Set `account.json` to `{"currency":"BTC"}` and express statement balances in BTC. Declare the expense accounts
before syncing. The import wizard still creates simple mappings; upload/write custom rules for fee columns.

Repeated/overlapping files retain the existing ID rules. Changing fee mappings does not rewrite previously
imported IDs. Imports made before fee splitting need a journal repair to separate their fees.
Cost annotations and virtual postings now fail explicitly rather than silently losing their meaning.

**Upgrading existing custom rules:** tally previously ignored explicit account2/accountN destinations.
It now honors them for new imports. Review those destinations and declare their accounts before the next
sync; an undeclared destination fails the whole sync in a strict book. Previously imported IDs stay unchanged.

Source: [hledger CSV import documentation](https://hledger.org/import-csv.html).
Executable examples: `packages/tally-connectors/tests/fixtures/filedrop_phoenix/` and
`packages/tally-server/tests/test_fee_imports.py` (including fractional-satoshi fees and repeat imports).
