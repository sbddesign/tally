# Creating accounts and categories

An authorized agent can create expense and income categories, assets, liabilities, and equity accounts.
The same dedicated agent credential used by `import_transaction` can call `add_account`; no extra browser
approval is required. Revoking the credential also revokes account creation.

Select the destination book, discover its tools, and call `add_account` with a full account path:

```http
POST /v1/books/{book_id}/tools/add_account
Authorization: Bearer <agent-credential>
Content-Type: application/json

{"account":"expenses:fees:lightning"}
```

The MCP bridge discovers the tool from the server manifest and accepts the same `account` argument.
Reconnect or refresh the MCP tool list after upgrading the server if your client caches tools.
Examples include `income:consulting`, `assets:self-custody:phoenix`, `liabilities:loans:personal`, and
`equity:contributions`. Paths must use one of those five roots, with nonempty colon-separated segments.
Journal directives, comments, control characters, and virtual-posting syntax are not account names.

Success returns `Created account expenses:fees:lightning.`; repeating the call returns
`Account expenses:fees:lightning already declared.` Existence checking and the declaration share the
journal write lock, including simultaneous retries. The writer validates and rolls back failed changes,
and uses its existing Git audit mechanism when enabled. Multi-file books store declarations in
`accounts.journal`; legacy single-file books store them in their main journal.

`list_accounts` and `account_balance` show new empty accounts immediately. Declaring an account moves no
money and does not create a feed, opening-balance transaction, or currency restriction. Use transaction
tools separately for movements or opening entries; currencies belong to postings. Imports continue to
reject undeclared accounts rather than silently creating them.

In the browser, **Balances → Add account** sets up an asset or debt kept by hand, with optional starting
balance and CSV imports. For expense or income categories, ask your connected agent to create one.
The **Categories** page shows categories with activity in the selected period; a new unused category
is still available to the agent before it appears in that spending view.
