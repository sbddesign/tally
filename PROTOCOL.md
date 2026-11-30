# TUI ⇄ Agent protocol

The Rust TUI (`tui/`, binary `tally-tui`) spawns the Python agent as a child
process and talks to it over stdin/stdout using **newline-delimited JSON**
(one object per line). The agent itself talks to the tally server over HTTP
(`TALLY_URL`, `TALLY_API_TOKEN`); the TUI never touches the ledger. Anything
the agent writes to **stderr** is a log line and should be ignored (or shown
in a debug pane).

Spawn command: the value of `$TALLY_AGENT_CMD` if set (split on whitespace),
otherwise `tally-agent serve`. The child inherits the TUI's environment, which
is how `TALLY_URL`, `TALLY_API_TOKEN`, `TALLY_BOOK` and `TALLY_AGENT_*` reach the agent.

## Agent → TUI

| type          | fields                                                                 | meaning |
|---------------|------------------------------------------------------------------------|---------|
| `ready`       | `model`, `server` (URL), `server_ok` (bool), `today` (YYYY-MM-DD or null) | sent once after startup; `server_ok` is false when the tally server could not be reached, in which case `today` is null |
| `books` | `books` (array of `{id,name,journal_dir}`) | available books; emitted at startup and on request |
| `book_selected` | `book_id`, `name` | selection acknowledged; restore this book's transcript |
| `status`      | `id`, `text`                                                           | progress text ("thinking…") |
| `tool_call`   | `id`, `tool`, `args` (object)                                          | the agent is calling a tool (on the tally server) |
| `tool_result` | `id`, `tool`, `result` (string, may be multi-line)                     | tool output |
| `approval_request` | `id`, `book_id`, `request_id`, `tool`, `args`, `summary` | local deletion confirmation with exact target/consequences |
| `approval_closed` | `id`, `book_id`, `request_id` | close the matching confirmation after response, expiry or shutdown |
| `answer`      | `id`, `text`                                                           | final assistant reply |
| `error`       | `id` (may be null), `text`                                             | something failed (startup errors have `id: null`) |
| `bye`         |                                                                        | agent is exiting |

## TUI → Agent

| type    | fields              | meaning |
|---------|---------------------|---------|
| `books` | | request the available books |
| `select_book` | `book_id` | select a book; succeeds only when idle |
| `ask`   | `id` (int), `book_id`, `text`  | user message; every response for it echoes the same `id` |
| `reset` |                     | clear only the selected book's conversation history |
| `approval_response` | `id`, `book_id`, `request_id`, `approved` (boolean) | human decision for the matching request; never model conversation text |
| `quit`  |                     | shut down |

Request events (`status`, `tool_call`, `tool_result`, `answer`, and request errors) include `book_id` and echo
the request `id`. An `ask` naming a different book is rejected. When several books exist and none was selected by
`--book` or `TALLY_BOOK`, startup emits `ready` and `books` without an acknowledgment; the client must select before
asking. With exactly one book, selection is automatic. Invalid explicit IDs fail startup.

Selection and reset requests during an active answer are rejected immediately. Tool clients and conversation histories
are separate per book for this process; clients restore visible transcripts on `book_selected`, not when sending the
selection request. Reset affects only the selected history. No conversation or transcript is stored persistently.

Deletion tools pause before HTTP. An unpredictable, single-use `request_id` binds the ask ID, book, tool and
immutable arguments. The agent waits at most 120 seconds without holding the session lock. Only a matching
response with JSON boolean `true` permits that call, once. Invalid/replayed/expired responses are ignored.
Decline, timeout, quit and stdin EOF deny; shutdown prevents later confirmations. Older TUIs cannot approve.

The TUI displays confirmation independently of model answers and tool output. Cancel is initially selected;
Tab/arrow keys choose Delete, Enter submits, Escape declines and Ctrl-C quits. Up/down scroll the full entry.
Pasted or typed chat text cannot approve. Transaction previews use the actual `inspect_transactions` response
for the ID/revision; the server still rejects a changed journal. Approval never enters model history or tool arguments.

Example session:

```
← {"type":"ready","model":"gemma4:e4b-it-qat","server":"http://127.0.0.1:8420","server_ok":true,"today":"2026-08-22"}
← {"type":"books","books":[{"id":"default","name":"Personal"}]}
← {"type":"book_selected","book_id":"default","name":"Personal"}
→ {"type":"ask","id":1,"book_id":"default","text":"What is my net worth?"}
← {"type":"status","id":1,"book_id":"default","text":"thinking"}
← {"type":"tool_call","id":1,"book_id":"default","tool":"net_worth","args":{}}
← {"type":"tool_result","id":1,"book_id":"default","tool":"net_worth","result":"ASSETS (USD value):\n ..."}
← {"type":"answer","id":1,"book_id":"default","text":"Your net worth is $174,581.60."}
```

Startup failures (bad token, server reachable but refusing the manifest) are
reported as `{"type":"error","id":null,"text":"failed to start agent: ..."}`
followed by the process exiting; an *unreachable* server is not fatal — the
agent starts with no selection and says so via `server_ok: false`. Request books and select one after connectivity returns.
