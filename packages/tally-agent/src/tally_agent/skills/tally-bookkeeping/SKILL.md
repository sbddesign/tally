---
name: tally-bookkeeping
description: "Categorize, create, correct or delete transactions and unused accounts in connected tally books using MCP or HTTP tools. Use for bookkeeping work; use the live tool manifest to resolve capabilities."
---

Tally's categories are ordinary `expenses:*` and `income:*` accounts. The journal is the source of truth;
the browser shows it and the agent maintains it. A request to categorize an existing payment means
changing its existing posting, not recording another payment.

Bookkeeping access does not grant credential, user or agent administration. Feed setup/re-key/removal and
Bitcoin setup/resume stay with the human operator; do not request their credentials or bypass missing tools.

Choose the intended book before writing. In MCP, `list_books` returns IDs and, on current adapters,
`default` / `configured_default` flags. Pass the intended `book` explicitly, especially when working
across books. A configured default is not evidence of which book the user means. HTTP clients use
`GET /v1/books`, then `GET /v1/books/{book_id}/tools` and `POST /v1/books/{book_id}/tools/{name}`.
Tool names may have a client-generated prefix: search the installed tally manifest, not only the user's verb.

## Direct CLI workflows

The same server tools are available through `tally-agent --book ID tool` without
running a model or local hledger. Omit the tool name to discover the live manifest;
use `tool NAME --describe` for its arguments. Use `tool NAME key=value` for simple
calls, or `tool NAME --json @request.json` / `--json -` for structured batch items
and multi-line entries. Inspect every per-item batch status, not only the exit code.

Use the dedicated credential already provisioned by the operator in the environment
or private `$XDG_CONFIG_HOME/tally/env` (default `~/.config/tally/env`). Environment
values override the file. Do not extract a token from MCP host configuration or ask
for a token-returning tool. Direct CLI calls using a file-loaded token print their
authenticated principal to stderr so a personal credential is visible as such.

## Categorize existing transactions

1. Use `list_accounts` for existing category paths. `ensure_account=true` on categorization
   declares a missing destination atomically; alternatively call `add_account` first.
2. `inspect_transactions` returns exact source IDs, postings and the current revision.
   Follow `next_offset` with the original `expected_revision` while `has_more` is true.
3. For one imported transaction, use its exact `ext_id` and inspected revision with
   `categorize_transaction`; for manual entries use the inspected numeric ID. Never guess IDs.
4. For import cleanup, `categorize_many` accepts up to 200 `{ext_id, to_account, from_account}`
   items (source defaults to `equity:unclassified`) and one inspected revision. It changes
   existing postings without adding cash movements. `ensure_accounts=true` declares destinations.
5. Read the batch's `applied`, `skipped_already_satisfied`, `rejected` and `rolled_back` results.
   Rejected items never change; a validation rollback undoes every proposed edit and retains
   the original revision. Correct causes before retrying; use the returned revision after success.
6. A stale revision means an edit or sync changed the book. Inspect again and re-evaluate
   the plan. Do not reuse an old numeric ID with a new revision.

For an uncertain merchant, ask the user only about the uncertain classification. Continue classifications
already authorized and clear. Do not treat all uncategorized entries as expenses: they may be income,
transfers, opening balances or credit-card payments.

## Splits, fees and corrections

`update_transaction` takes one complete replacement `journal_entry`, the ID and revision from inspection.
Edit the exact entry you read. Preserve its date/description unless changing them was requested, and retain
unrelated postings, costs, comments and provenance tags (`ext_id`, `connector`, etc.). The tool rejects
multiple transactions, journal directives, stale revisions and changes that fail accounting checks.

Separate postings with at least two spaces between the account and amount. This synthetic $103 purchase
keeps the cash movement while splitting its principal and fee:

```text
2026-08-18 Synthetic purchase  ; ext_id:fixture:purchase
    assets:bank:checking  $-103.00
    expenses:groceries  $80.00
    expenses:household  $20.00
    expenses:fees  $3.00
```

Do not replace a fetched transaction's actual provenance with this example. For Bitcoin, copy decimal
strings and cost annotations exactly; floating-point rounding can lose sats or millisats. If a change fails
a balance assertion, investigate the discrepancy; do not delete the assertion or invent an offset.

## Remove incorrect entries or unused accounts

For a user-selected incorrect transaction, inspect its date, description, amounts and source ID first.
Call `delete_transaction` with that transaction's ID and revision, then inspect again before any next deletion:
numeric IDs shift when entries disappear. Never reuse an old ID with a fresh revision. This removes one whole
entry, including all of its postings. Use `update_transaction` for a correction to only one leg.
Report returned reconciliation differences; never invent a balancing adjustment. A surviving duplicate keeps
its import-ID protection. Correct the source before refreshing, because a deleted ID can be imported again.

Before `delete_account`, double-check the intended book and exact full account path with `list_accounts` and
`inspect_transactions`. Explain that this removes the unused account, its feed mapping and pending manual
uploads, with no in-app undo. Ask the user to explicitly confirm that exact account before calling the tool;
if that confirmation is already present in the conversation, do not ask again. Triple-check the confirmed
book/path against the call arguments and repeat the exact path in `confirm_account`. Never delete on a guess,
infer consent from a zero balance, or delete transactions merely to bypass the refusal for an active account.
The server refuses accounts with postings, balance checks, child accounts or built-in bookkeeping roles.
Read `list_accounts` and `list_feeds` afterward to verify removal.

## New entries and names

- `add_transaction`: one simple USD transfer/payment between two accounts; a positive amount moves from source
  to destination. Expenses paid by card move from a liability to an expense; paying the card moves from a
  bank asset to the card liability and is not another expense.
- `import_transaction`: multiple signed postings with decimal-string amounts and a stable source-prefixed
  `ext_id`. All explicit amounts balance per currency; one principal leg may omit its amount. Include the
  wallet's net movement including fees. Retries with the same ID skip the write; they do not correct an entry.
  Use this tool for non-USD amounts too. Supply numeric strings and explicit `currency` fields on every
  posting, including inferred legs; never remove a sat/msat unit without putting it in `currency`.
  Treat the supplied source ID as opaque: copy the exact `ext_id`, including every prefix and punctuation
  mark. Name that field explicitly when passing instructions between agents. Check the returned `ext_id`
  tag against the supplied value before confirming success or retrying. If it differs, stop and report
  the mismatch; importing again with the intended ID could duplicate the payment. Provenance-preserving
  editing tools cannot repair an incorrect import identity; hand that repair to the operator.
- `rename_account`: rename an account and descendants with their feed mappings, preserving amounts.
  Its destination must be unused and in the same account type. Use categorization for a single payment.

Inspect the resulting entry/balance and use `check_book` when the workflow warrants it. Report the selected
book, changes made and any unresolved items. A submitted call or queued sync is not proof of completion.

If the connection fails during a write, its outcome is unknown: the server may have committed before the
response was lost. Reconnect to the same book and inspect current entries before retrying. Reuse a stable
`ext_id` for an import retry; for edits, fetch a fresh revision and verify whether the intended change already
landed. Do not blindly repeat `add_transaction`. If the server remains unavailable, report the last verified
step and the uncertain write so the user knows what still needs checking.

If a named tool is missing, refresh tool discovery and compare the installed client/server release.
An older adapter may lack multi-book selection, and an older server may lack editing. Report the precise
missing capability; do not invent a tool or replace an edit with `add_transaction`. Skills provide guidance,
not credentials or extra authority. No shell or direct journal-file access is needed on the agent's machine.
