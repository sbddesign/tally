# tally-tui

A terminal chat UI for the tally accounting agent (`tally-agent`). It spawns
the agent as a child process and talks to it over stdin/stdout using the
newline-delimited JSON protocol described in [`../PROTOCOL.md`](../PROTOCOL.md).
The agent, in turn, calls the tally server's HTTP API, so a server must be
running and `TALLY_URL` / `TALLY_API_TOKEN` must be set in the environment.

## Build

```sh
cd tui
cargo build --release
```

The binary is at `target/release/tally-tui`. Copy it somewhere on your `PATH`
if you like (`cp target/release/tally-tui ~/.local/bin/`).

## Run

```sh
export TALLY_URL=http://127.0.0.1:8420 TALLY_API_TOKEN=...   # the server, and your personal token (Settings → API tokens) or the shared key
tally-tui
```

By default it runs `tally-agent serve`, so `tally-agent` needs to be on your
`PATH` (for example `uv tool install /path/to/tally/packages/tally-agent`).

### Overriding the agent command

Set `TALLY_AGENT_CMD` to run any command that speaks the protocol; it is split
on whitespace:

```sh
TALLY_AGENT_CMD="uv run --project /path/to/tally tally-agent serve" tally-tui
TALLY_AGENT_CMD="/path/to/tally/.venv/bin/tally-agent serve" tally-tui
```

If the agent cannot be started, the TUI shows an error screen with the command
it tried and how to fix it (press `q` or `Esc` to quit). If the agent starts
but cannot reach the tally server, the header shows the server URL marked
`(unreachable)` and a warning line appears in the transcript.

## Keys

| Key                | Action                                              |
|--------------------|-----------------------------------------------------|
| `/book` + `Enter` | open the book picker; arrows choose, Enter selects, Esc closes |
| `/book ID` + `Enter` | select a book by its stable ID |
| `Enter`            | send the message                                    |
| `↑` / `↓`          | scroll transcript one line                          |
| `PgUp` / `PgDn`    | scroll transcript ten lines                         |
| `Tab`              | expand / collapse tool results (global toggle)      |
| `F2` or `Ctrl-L`   | show / hide the agent's stderr log (last 200 lines) |
| `Ctrl-R`           | reset the selected book's conversation                              |
| `Ctrl-C` / `Esc`   | quit (sends `quit`, waits ~1s, then kills the agent)|
| `←`/`→`, `Home`/`End`, `Ctrl-A`/`Ctrl-E` | move the cursor in the input   |
| `Ctrl-U` / `Ctrl-W`| clear the input / delete the previous word          |

While a request is in flight a spinner and the agent's latest status text are
shown; switching books and resetting are disabled. You can keep typing but cannot submit another message until the answer
(or an error) arrives.

## Development

```sh
cargo test                     # unit tests (protocol parsing, app state, wrapping)
TALLY_TUI_FAKE_AGENT="python3 /path/to/fake_agent.py" cargo test   # also runs a round-trip test against a fake agent
cargo clippy --all-targets
```

Use `tally-tui --book ID` or `TALLY_BOOK=ID tally-tui` for an initial selection; the flag wins. With several books and
no selection, a picker appears at startup. The header always shows the active book. Conversations and transcripts
are independent for each book and restored when switching, for this terminal session only.
