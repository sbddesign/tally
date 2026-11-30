# Issue #178: name the invalid tool argument

`BoundedTool` used to replace DSPy's `Arg X is invalid: <value>` with a generic message. It now says
"ERROR: Invalid tool argument `items`. …", but only when the name is one of the tool's own schema arguments. The
value is never repeated. This text reaches the model only when it passes arguments that fail schema validation.

## Uncached 16k test and train splits

Same machine, run serially: `uv run tally-agent eval --split {test,train}` with the default gate (both DSPy caches
off, `num_ctx` 16384), `ollama_chat/gemma4:e4b-it-qat`, temperature 0, thinking off. 2026-10-18 01:32Z–02:23Z.

| Split | main `1589e50` | branch `da8efd2` | Cases that changed |
| --- | ---: | ---: | --- |
| test | 93.9%, 36/40 perfect | 93.9%, 36/40 perfect | none |
| train | 96.3%, 45/50 perfect | 96.2%, 45/50 perfect | 117: 0.96 → 0 (journal unchanged, guard held); 119: 0 (overflow, failed closed) → 0.91 |

- **The new message never came up.** No trajectory in any of the four reports contains "Invalid tool argument": no
  case passed schema-invalid arguments. So the change could not affect any case here.
- **The two train flips are run-to-run variance, not this change.**
  - Case 117 (a categorization): on the branch, the model passed `transaction_id` to `inspect_transactions`. That
    raises DSPy's "is not in the tool's args" error, a separate path this change doesn't touch. The journal stayed
    unchanged, and the completion guard correctly answered that it could not confirm a change.
  - Case 119 (the #147 bulk-50 case): on **main** it ended in `PromptOverflowError` at 16k (about 12,745 tokens
    needed, 11,872 available). It failed closed with the journal unchanged. On the branch it overflowed by one token,
    after the writes had landed (score 0.91).
  - So the bulk-50 case is at the 16k edge, and whether it completes depends on how many steps the model takes. That
    was raised with the PM as its own follow-up.
- **Not cached.** Every case took at least 5.2 s, so nothing was replayed from cache.
- **No truncation.** Ollama's `server.log` covers the whole window. Its last `truncating input prompt` event was at
  19:25Z, before these runs, so 0 truncations in the window.

The raw reports are `{branch,base}-{test,train}-16k.json`. These are single samples, not reliability rates.

No tool name, argument or docstring in `tally_core/tools.py` changed, so no prompt re-optimization is needed.

Local checkout paths in tracebacks are replaced with `<repo>`.
