# Agent guide

This repository builds **tally**, a private, self-hosted accounting engine where hledger remains the source of truth and agents do most bookkeeping through authenticated HTTP tools.

## Start here

- Read [VISION.md](VISION.md) for the project trajectory and the trade-offs that should guide new features.
- Read [PRODUCT.md](PRODUCT.md) before product or UI work. It captures the intended household user, boundaries, and open decisions.
- Read [DESIGN.md](DESIGN.md) before changing browser surfaces. The Jinja/CSS implementation should stay aligned with that design system.
- Read [README.md](README.md) for setup, package layout, API shape, and current user-facing behavior.
- Read [PROTOCOL.md](PROTOCOL.md) before changing the Rust TUI or JSON-lines agent protocol.

## Layout and commands

This is a `uv` workspace with Python packages under `packages/` and a Rust TUI under `tui/`:

- `packages/tally-core`: hledger wrapper, journal layout, `JournalWriter`, and accounting tools.
- `packages/tally-connectors`: SimpleFIN, Strike, bitcoin, and filedrop connector implementations.
- `packages/tally-server`: FastAPI API, HTMX/Jinja browser UI, sync service, auth, books, and agent connections.
- `packages/tally-agent`: local DSPy/ReAct agent, MCP adapter, evals, prompt optimization, and TUI server.
- `tui`: ratatui chat client.
- `deploy`: Docker, NixOS, Tailscale, release/install helpers.

Common commands:

```sh
make sync          # uv sync --all-packages --all-extras
make test          # Python pytest + Rust cargo test
make lint          # ruff check
make fmt           # ruff format/check --fix where configured
uv run pytest -q   # Python tests only
cd tui && cargo test
```

Tests need `hledger` on `PATH`. The repo targets Python 3.12+ even if a local tool creates a newer virtualenv.
Ruff uses a line length of 120 (`pyproject.toml`).

### Adding a connector

Implement `tally_connectors.base.Connector` in `tally_connectors/<kind>/connector.py`,
decorate it with `@register`, and import it in `registry._load_builtin`. Return a
`Snapshot` and add recorded fixtures plus connector tests. The sync engine handles
staging, book destinations, deduplication and journal writes.

### Releases

Official source releases follow [deploy/RELEASING.md](deploy/RELEASING.md). Keep
`release.toml`, Python/runtime/lock versions and Cargo versions consistent; run
`python3 deploy/check_release.py`. Publication must satisfy the recorded gates.

`make release` builds the client artifacts in `dist/`; the server serves them from
`TALLY_DIST_DIR`. `make publish` builds and copies those artifacts to `TALLY_HOST`
(an SSH destination supplied through the environment). Keep deployment values in
the gitignored `.envrc` / `deploy/.env`, never in committed examples.

### Agent prompts and evals

Optimized prompts live in `packages/tally-agent/src/tally_agent/prompts/*.json`.
After deliberate tool-contract changes, update `packages/tally-agent/src/tally_agent/evals/dataset.py`
and run `uv run tally-agent optimize`, then `uv run tally-agent eval --split test`.
These commands need the configured model provider (by default Ollama with
`gemma4:e4b-it-qat`). Record the model, results and any unavailable-provider blocker.

## Non-negotiables

- **The journal is the source of truth.** Do not store balances or transactions only in SQLite. SQLite tracks rebuildable sync state plus non-rebuildable identity/control-plane metadata such as users, passkeys, API tokens, agent connections, and retained account destinations.
- **All journal writes go through `tally_core.writer.JournalWriter`.** The writer locks, writes, validates with `hledger check`, rolls back on failure, and optionally commits to git. Do not open journal files directly for writes from server/tool code.
- **Auth flows through `tally_server.auth.resolve`.** Principals are operator, invited user, or dedicated agent. Agents are not their owners and must not receive user/admin routes or credential-management abilities.
- **Agent tools are a prompt contract.** Tool names, argument names, and docstrings in `tally_core/tools.py` and operational tools are consumed by optimized prompts, MCP clients, and evals. Deliberate tool changes require eval updates and prompt re-optimization.
- **The built-in agent has no hledger and no internet.** It talks to `/v1/books/{book_id}/tools/*`; the server performs side effects.
- **Imported transaction identity is provenance.** `import_transaction` requires an exact source-prefixed `ext_id`. Never shorten, normalize, repair, or retry under a different ID after a mismatch; stop for operator repair.
- **Browser bookkeeping stays intentionally limited.** The UI is mainly a read window plus feed/book/account administration. Categorization and transaction editing belong to tools/agents unless PRODUCT.md says otherwise.
- **No deployment secrets in git.** Hostnames, IPs, API keys, personal data, and real household financial data stay in ignored environment/config files.

## Filing issues and pull requests

This repository is public. Before you open an issue, pull request or comment, whether through the web forms, `gh` or
the API, remove private information from the text, attachments, logs, fixtures and evaluation evidence: real balances
and amounts, account, routing or card numbers, names, emails, addresses, hostnames and IPs (including Tailscale names),
home-directory paths, API keys and tokens, and screenshots of real books. Use obvious placeholders instead. If the
problem can't be shown without real data, stop and ask the person you work for. The issue forms in
`.github/ISSUE_TEMPLATE/` and `.github/pull_request_template.md` carry the same checklist, and the `privacy-check`
workflow fails a pull request until its private-information box is ticked.

## Agent access model

Dedicated agent connections can be created from **Settings → Agent connections**. A connection may have access to all books or only selected book IDs. Enforce that scope consistently:

- `GET /v1/books` must only enumerate permitted books for scoped agents.
- Tool discovery and tool execution must use explicit `/v1/books/{book_id}/...` URLs and reject out-of-scope IDs.
- MCP per-call `book` overrides do not change the configured default and must not bypass server enforcement.
- Restricted agents cannot create new books, because new books are outside their selected scope until a human creates a new connection.
- Shared feed refreshes can touch multiple books. If a restricted agent would refresh a feed mapped to books outside its scope, refuse instead of writing to hidden books.
- Apply that refusal to `refresh_account` and manual-account opening balances, statement balances and CSV commits too: those tools can start a shared refresh internally. Creating a manual account without an opening balance does not refresh the feed.
- Scoped run views derive results from visible book rows. Before those rows exist, expose only the shared run lifecycle. Unattributed warnings, fetch windows and request totals are omitted; inspect the unrestricted browser view for full connector diagnostics.

Agents still cannot manage credentials, users, passkeys, personal tokens, other agents, feed credential setup/re-key/removal, or bitcoin wallet setup/resume.

## Working with imports and edits

- Sync imports are append-only and deduplicated by `ext_id` per book.
- For external imports, include the original source prefix and punctuation in `ext_id` exactly as supplied.
- Use `add_account` before recording or importing into a new declared account in multi-file books.
- Use `inspect_transactions` before `categorize_transaction`, `update_transaction`, or deletion. Read again after each write because revisions and transaction IDs can change.
- `categorize_transaction` moves an existing posting; it must not create a duplicate cash movement.
- `update_transaction` must preserve provenance tags and supply exactly one complete replacement transaction.
- Deletion tools require explicit human confirmation of the exact book/path or inspected transaction and revision; never infer consent from a zero balance.

## Verification expectations

Before opening a PR, run the narrow tests covering your change and broaden when shared contracts move:

- Core import/writer changes: `uv run pytest packages/tally-core/tests -q`.
- Server auth/API/sync/UI changes: relevant `packages/tally-server/tests/...`, then broader server tests if time allows.
- Agent/MCP/tool-contract changes: `uv run pytest packages/tally-agent packages/tally-server/tests/test_account_tools.py packages/tally-server/tests/test_bookkeeping_tools.py -q` as applicable.
- Rust TUI changes: `cd tui && cargo test`.
- Full confidence: `make test`.

If a tool signature or description changes, update eval cases and run/record the relevant `tally-agent eval` path when the required model is available.
