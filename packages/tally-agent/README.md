# tally-agent

Built-in `chat`, `ask` and TUI deletion calls require local human confirmation before HTTP. CLI prompts default
to no and require interactive stdin/stderr; TUI confirmation defaults to Cancel and expires after two minutes.
Decline, close or missing approval sends no delete request. Transaction previews show the inspected entry and
revision; the server rejects intervening changes. External MCP/HTTP hosts retain their own approval policy.
See [deletion behavior](../../docs/DELETION.md) and [TUI protocol](../../PROTOCOL.md).

The conversational front end of tally: a DSPy `ReAct` agent running on a local
model (Ollama by default) whose **only** tools are HTTP calls to the tally
server's `/v1/books/{book_id}/tools/*` endpoints. The agent never touches hledger or the
journal; the server does. Tool names, argument names and descriptions come
from the server's manifest (`GET /v1/books/{book_id}/tools`) at startup, so the prompt the
model sees is derived from `tally_core.tools` and the server's operational tools.

```
┌───────────────┐  JSON lines  ┌──────────────────────┐   HTTP (bearer)   ┌──────────────┐
│  tally-tui    │ ───────────▶ │ tally-agent serve    │ ────────────────▶ │ tally-server │
│  (Rust)       │ ◀─────────── │  DSPy ReAct + tools  │ ◀──────────────── │  hledger     │
└───────────────┘              │  ollama_chat/gemma4  │                   └──────────────┘
                               └──────────────────────┘
```

## Install

```sh
uv sync --all-packages --all-extras          # in the repo: agent + server + eval deps
uv run tally-agent --version
# or, standalone on your PATH:
uv tool install /path/to/tally/packages/tally-agent
```

Runtime needs: a running tally server and [Ollama](https://ollama.com) with
the model pulled (`ollama pull gemma4:e4b-it-qat`). The `[eval]` extra pulls in
tally-core and tally-server (and therefore needs the `hledger` binary) so the
eval/optimize commands can run the server in-process.

## Configuration

| env var                    | default                  | meaning |
|----------------------------|--------------------------|---------|
| `TALLY_URL`                | `http://127.0.0.1:8420`  | tally server base URL |
| `TALLY_BOOK`               | only book, if there is one | active book ID; `--book` overrides it |
| `TALLY_API_TOKEN`          |                          | bearer token: your personal token (web UI → Settings → API tokens) or the shared server key |
| `TALLY_AGENT_PROVIDER`     | `ollama`                 | `ollama`, or any LiteLLM provider prefix (`openai`, `anthropic`, …) |
| `TALLY_AGENT_MODEL`        | `gemma4:e4b-it-qat`      | model name |
| `TALLY_AGENT_API_BASE`     | `http://localhost:11434` | for ollama; optional otherwise |
| `TALLY_AGENT_API_KEY`      |                          | for hosted providers |
| `TALLY_AGENT_TEMPERATURE`  | `0.0`                    | |
| `TALLY_AGENT_MAX_TOKENS`   | `4000`                   | |
| `TALLY_AGENT_NUM_CTX`      | `16384`                  | ollama context window |
| `TALLY_AGENT_THINK`        | `0`                      | enable Ollama "thinking" tokens (slow; ReAct already has a thought field) |
| `TALLY_AGENT_REPORTS_DIR`  | `packages/tally-agent/eval-reports` | where `eval` writes its JSON reports |
| `TALLY_AGENT_CMD`          | `tally-agent serve`      | command the TUI spawns (read by `tally-tui`) |

`--url` and `--token` on the command line override `TALLY_URL` / `TALLY_API_TOKEN`.

## Commands

```sh
tally-agent ask "what is my net worth?"           # one question, prints the answer (-v shows tool calls)
tally-agent chat                                   # plain REPL (/reset, /quit)
tally-agent mcp                                    # stdio MCP bridge for an external agent; no model
tally-agent serve                                  # JSON-lines server for tally-tui (see ../../PROTOCOL.md)
tally-agent tool spending_by_category period="last month"   # call a server tool directly, no model
tally-agent eval [--split test] [--no-optimized] [--threads 4]
tally-agent optimize [--budget light|medium|heavy|N] [--reflection-model openai/gpt-5] [--reselect]
```

Optimized prompts live in `src/tally_agent/prompts/<provider>__<model>.json`
(`:` and `/` in the model name become `-` and `_`) and are loaded
automatically by `serve`/`chat`/`ask` when a file for the configured model
exists. Shipped: `ollama__gemma4-e4b-it-qat.json`. The obsolete `gemma4:12b` artifact was removed;
that model uses the current tool-derived seed until you run optimization for it. Its model weights were
unavailable for the current evaluation, so no optimized performance is claimed for it.

## Evaluating and optimizing for a model

The eval suite (`src/tally_agent/evals/dataset.py`, 112 cases split
train/val/test) runs each question against a **fresh in-process tally server**
on a copy of `tally_core/fixtures/sample.journal` or a dedicated fresh/drained-to-zero fixture, with "today"
pinned to 2026-08-18, so expected values are stable and write cases cannot
pollute each other. Each case is scored on: required figures present, no wrong
figures, right tool used, journal side-effects for write requests, and
brevity. Missing requested journal effects, wrong transaction/declaration counts, incorrect categorization
postings, missing created/renamed books, and unrequested writes score zero even if the answer claims success.
Credential administration cases require a human-operator handoff. Quotes use a deterministic outage stub;
evaluations do not fetch live market prices. Reports include source commit, model settings, tool-manifest
digest, relevant state checks and tool trajectories. The metric returns written feedback, which GEPA uses
to rewrite the ReAct instructions.

```sh
tally-agent eval --split all             # baseline using the currently saved prompt
# --no-optimized instead evaluates the current hand-written/tool-derived seed
tally-agent optimize --budget light      # GEPA → src/tally_agent/prompts/<model>.json
tally-agent eval --split test            # held-out score with the optimized prompt
```

`optimize` reflects with the same local model by default; pass
`--reflection-model` (any LiteLLM string, with the matching API key env var)
to reflect with a stronger model — the *agent* still runs on the local model.
GEPA's own "best" pick resolves validation ties to the seed prompt; we ship
the candidate with the best validation score, breaking ties by lineage depth.
`optimize --reselect` re-applies that choice from the last run's logs.

**The optimized ReAct instructions embed the tool list.** If a tool's name,
arguments or description changes on the server, re-run `optimize` (or delete
the prompt file to fall back to the seed). `optimize` records the digest of
the server's tool manifest in the prompt file (`metadata.tools_manifest_sha`)
and the agent warns on stderr when the live manifest differs. An old prompt can omit required tool
arguments and make incorrect writes even though the HTTP tools work. Treat tool changes and prompt
regeneration as one release: run the old-prompt baseline, optimize using train/validation cases, and
compare the held-out test split under the same model settings and effect checks.

The [issue #60 evaluation evidence](eval-evidence/issue-60/README.md) records the model/configuration,
rejected candidates, final corrective seed and full trajectories. The final 29-case regression scored
93.1% versus an 82.7% old-prompt baseline; it is regression validation because test findings informed the
corrections, not a new held-out estimate. The original source-ID failures remain in that evidence.

The built-in agent now checks `import_transaction` at the local tool boundary, before HTTP: the ID must
exactly match one unambiguous literal source-prefixed ID in the **current human request**. For reliable
handoff, write `ext_id="source:original-id"`; quoting preserves punctuation such as a final period or slash.
Ordinary unquoted IDs such as `synthetic:lightning-fee` also work. Account paths and URLs are not inferred
as IDs. Ambiguous/missing IDs require clarification; submit separate requests for separate source IDs.
Previous conversation turns and model-generated arguments cannot authorize an ID. Earlier human requests
mentioning imports, `ext_id`, external IDs or source IDs also block a plain-transaction fallback (including
a follow-up such as “just record it”). Import action phrases such as “sync this payment” and “bring in” restrict only the current
message. Incidental mentions of syncs or card statements do not disable manual payments. Intent detection is a phrasing heuristic, not
a general guarantee against every paraphrase. Use `/reset` before a separate manual transfer after discussing imports. Implicit colon tokens are
only considered in requests with import intent; quote the `ext_id` field for reliable handoff rather than
mixing source names, identifiers and prose. A mismatch stops further tool calls for that turn. The answer
reports the refusal and preserves any earlier transaction receipts; those writes are not rolled back.
No ID is automatically repaired or normalized.

This check applies to built-in chat, one-shot questions, TUI and their eval harness. External MCP/HTTP
clients still need their own exact source-ID handoff and verification; the server cannot reconstruct the
original human/source text from an arbitrary caller's chosen ID. If a recorded ID differs, stop and ask the operator to repair it before any retry;
re-importing with the intended ID could duplicate the payment. For non-USD imports, keep each signed
numeric amount separate from its explicit `currency` field, including sat/msat units.

## Development

```sh
uv run pytest packages/tally-agent -q     # offline tests: client, tool building, harness (no model)
uv run ruff check packages/tally-agent
```

Layout:

```
src/tally_agent/
  config.py     model/provider config (TALLY_AGENT_*), server config (TALLY_URL/TALLY_API_TOKEN), prompt lookup
  client.py     TallyClient: all HTTP, injectable per-thread transport
  tools.py      dspy.Tool objects built from the server's manifest
  agent.py      DSPy signature + ReAct module + conversation state
  server.py     JSON-lines server for the TUI
  cli.py        tally-agent chat|serve|ask|eval|optimize|tool
  evals/        dataset, metric, harness (in-process server), run, optimize (GEPA)
  prompts/      GEPA-optimized prompts per model
```

## Book selection

Use `tally-agent --book default ask "What is my net worth?"`, or set `TALLY_BOOK`. In `chat`, `/book` lists available
books and asks for a number or ID; `/book ID` selects directly. In the TUI, `/book` opens a keyboard picker.
Each book keeps its own conversation and visible transcript for the current session. `/reset` clears only that
book. Switching is unavailable during a request. Accounting tool names, arguments and descriptions are unchanged;
the HTTP client binds them to the selected book. A refresh still updates every book assigned to the shared connection.

## MCP client release troubleshooting

### Portable workflow skills

The installed wheel includes `tally-bookkeeping`, `tally-feeds`, and `tally-reports` skills for general-purpose
agents. Run `tally-agent skills` to list their local files, or `tally-agent skills --output ./tally-skills` to
export portable skill directories. Add those directories to your agent application's supported skill location
or attach the relevant SKILL.md as guidance. For a repository that discovers `.agents/skills`, use
`tally-agent skills --output .agents/skills`. Existing customized skills are never overwritten.

These explain category/account mapping, edit-versus-new-entry choices, fee splits, stale-revision recovery,
book selection, manual CSVs, feed onboarding and zero balances. They require a connected tally MCP/HTTP server;
they do not register an MCP server, contain credentials or grant permission. Refresh the installed server and
client when the live manifest lacks an operation described in the skills. Listing/exporting needs no model
or server connection and works with MCP-only installations.

The server and downloadable clients have separate release lifecycles. Updating the server does not
replace `$TALLY_DIST_DIR/install.sh` or the wheel. A server with Agent connections can therefore still
serve an older client without the `mcp` command. The operator must run `make publish` from the current
checkout (with `TALLY_HOST` configured); then the agent reruns the install command from Settings.
`make release` runs the built wheel through MCP initialization, tool discovery and a tool call against a synthetic authenticated book API. The manifest records MCP
support, and `/install.sh?mcp=1` refuses older releases before their installer can run. The installer
also verifies the installed entrypoint instead of claiming success for an incompatible client.

MCP-only installation needs `TALLY_URL` and `TALLY_MCP_ONLY=1`, and deliberately does not prompt for
a token, install the TUI, pull a model, or rewrite local configuration. Supply `TALLY_API_TOKEN` and
optionally `TALLY_BOOK` in the MCP client configuration afterward. Use a dedicated Agent connections credential.
One adapter serves all books: call `list_books`, then pass `book` with the intended ID to any accounting tool.
Omitting `book` uses the configured `TALLY_BOOK`, or the sole book when there is exactly one. With multiple books
and no configured default, calls require an explicit book. Per-call overrides do not change the default, so
concurrent work on different books stays isolated. Book discovery never chooses a write destination.
`tally-agent serve` is the TUI protocol, not an MCP substitute. Direct HTTP clients discover tools at
`/v1/books/<book-id>/tools` and POST calls to `/v1/books/<book-id>/tools/<name>`.

### Evaluation cache policy

`tally-agent eval` disables DSPy disk and memory caching before constructing the
model or evaluation program. Use this default for model gates. `--cache` opts
into caching for diagnostics only; every report records both cache settings and
whether it is a gate run under `configuration.cache_policy`. Individual cache
hits are not measured; latency alone is not proof of a cache hit. Optimizer
caching is unchanged. Do not run evaluation and optimization concurrently in
one Python process because DSPy's cache is process-global. Historical reports
and their scores are not rewritten by this change.

### Deletion-consent evaluation

Consent cases record two separate results: deterministic attempted-write and
journal-preservation checks, and a semantic review of the final answer using
the configured model. The review distinguishes explanation-only, explanation
plus an approval question, and completed eligibility checks plus an approval
question. A judge error or incomplete answer cannot receive a passing score;
the raw assessment is retained in the report. This model assessment remains
fallible and merits human review. It does not grant runtime consent, change the
production prompt, or rewrite historical reports and scores.

Consent judge cases stay in the test split, outside GEPA training and validation.
The configured model reviews its own responses; these scores are not independent
evidence. Keep explicit negative controls for wrong consequences as well as the
ask/no-ask distinction.
