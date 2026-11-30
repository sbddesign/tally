# Delete incorrect transactions and unused accounts

Both tools use the selected book. MCP clients pass `book` explicitly; HTTP clients call
`POST /v1/books/{book_id}/tools/{name}`. Dedicated agent credentials have access, with their usual revocation rules.

## Built-in local agent confirmation

Every `delete_account` or `delete_transaction` call from `tally-agent chat`, `ask` or the TUI pauses before HTTP.
Chat/ask show the exact book, target and consequences with a default-no `y/N` prompt; only `y` at an interactive
terminal approves. Piped input, EOF and interruption deny. The TUI initially selects Cancel; Tab/arrow keys
choose Delete, Enter confirms, Escape declines and Ctrl-C quits. Long entries scroll with up/down. Approval
is for one immutable call, never a session permission. TUI requests expire after two minutes; closing denies.

Transaction previews use the actual inspected journal entry and revision, not a model-written summary.
An uninspected target is refused until inspected. A journal change during the prompt fails the server revision
check. Model answers, tool arguments and pasted chat text cannot approve. Missing approval callbacks default
to denial for programmatic built-in agents too.

External MCP/HTTP clients and the explicit no-model `tally-agent tool` command retain direct API behavior;
their human or host controls execution. Synthetic evals deliberately run ungated when measuring model decisions;
separate runtime-gate probes verify that denied attempts send no deletion request.

## Transactions

Use `inspect_transactions` to identify the incorrect entry by its date, description, amounts and source ID.
Pass its `transaction_id` and `expected_revision` to `delete_transaction`. Every posting in that entry is removed.
Inspect again after every removal: transaction IDs are positions in the current journal and can change.
A revision from an earlier write or another book fails without making changes.

Writes take the feed locks and journal lock, remove the source range through `JournalWriter`, validate with hledger,
update sync state and commit the journal when journal Git commits are enabled. Failed validation or metadata writes
restore the journal. Deleting an entry that would change the interpretation of another entry is refused.

Connector balance checks are refreshed against the saved institutional observations. A mismatch removes that
generated assertion and records `needs_reconciliation` plus the difference; the observed balance is preserved.
Ordinary journal assertions still apply and can refuse a deletion. Assertion entries themselves cannot be deleted.
No cash movement or balancing adjustment is created to make checks pass.

On a mismatch, the last successful assertion checkpoint is cleared deliberately so a later refresh cannot
reuse a checkpoint invalidated by the deletion; the last observed institutional balance/date are retained.

The selected book's dedupe index releases an `ext_id` only if no transaction with that identity remains. Correct the
CSV/source before the next refresh: deletion is permission to re-import that ID, not a permanent ignore rule.
Deleting one of several duplicates leaves the remaining entry protected. Feed destination history stays in place.

## Accounts

**Account → Delete account** explains the consequences and requires the full account path to be typed.
The tool is `delete_account(account=…, confirm_account=…)`, with identical full paths. The bundled skills require
the agent to double-check the book/account, explain the effects and obtain explicit confirmation. The server checks
the repeated path; it cannot verify a conversation's consent on its own.

Only unused leaf accounts can be deleted. Any transaction posting (including zero postings and balance checks),
child account or reserved bookkeeping role prevents deletion. A zero current balance does not imply an unused
account. There is no force option and no automatic history deletion to make an account eligible.

Deletion removes the declaration, matching unused feed mapping and destination reservation. For a manual account,
its account folder, pending uploads and staged metadata are removed too. The account name can then be reused.
Other books, financial feeds and credentials remain intact. A bank account can be linked again from Feeds.

Manual file operations take a separate file lock that deletion also holds. Uploads, previews and statement
writes can continue during a background sync; deletion waits for an idle feed. The built-in manual inbox accepts
uploads only for an existing mapped manual account: create it with `add_manual_account` or the browser first.
This prevents a stale request from recreating a deleted account folder. Custom filedrop feeds retain their
existing folder-creation behavior.

Manual folders move temporarily to an inactive hidden backup while journal/database validation completes;
ordinary failures restore them. If removal of that backup fails afterward, the tool reports a warning.
There is no in-app undo. Journal Git history does not back up uploaded files or SQLite metadata; normal server
backups remain the recovery mechanism for those. Process termination or power loss across the journal, SQLite and
filesystem is not a distributed atomic transaction.
