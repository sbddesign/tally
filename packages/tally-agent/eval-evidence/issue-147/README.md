# Issue #147 — 16k context overflow

The original failing 16k train report from #141 remains at
[`../issue-128/train-16k.json`](../issue-128/train-16k.json), with its
[`context audit`](../issue-128/train-16k-context-audit.json). This directory
retains a new current-main reproduction and the guarded run of the same
synthetic bulk-50 case (dataset case 119). No real household data is used.

| Run | Source head | Score | Ollama truncation events | Persisted categorization | Answer |
| --- | --- | ---: | ---: | ---: | --- |
| Before | `0a7840d` | 0 | 7 | 0/50; journal unchanged | Incomplete promise to categorize; no `categorize_many` call |
| Guarded, compact rows (sample 1) | `9f0265d` | 1 | 0 | 50/50; one `categorize_many` call, 50 `applied` statuses, 50 transactions retained | Confirms all 50 after the write |
| Guarded, compact rows (sample 2) | `9f0265d` | 1 | 0 | 50/50; one `categorize_many` call, 50 `applied` statuses, 50 transactions retained | Confirms all 50 after the write |
| Guarded, merged main | `8c82856` | 1 | 0 | 50/50; one `categorize_many` call, 50 `applied` statuses, 50 transactions retained | Confirms all 50 after the write |

The raw reports are [`baseline-16k.json`](baseline-16k.json),
[`fixed-16k.json`](fixed-16k.json) and
[`fixed-16k-repeat.json`](fixed-16k-repeat.json), plus the merged-head
[`current-16k.json`](current-16k.json). They include the exact question, trajectory,
provider prompt-token counts, score, journal-change flag and persisted posting
count. [`context-audit.json`](context-audit.json) records the log windows:
seven Ollama `truncating input prompt` events in the baseline and zero in each guarded run. The log
count is server-wide within each window; concurrent clients could contribute.
Provider counts in each report come from that run's DSPy LM history.

All three runs set `ollama_chat/gemma4:e4b-it-qat`, `num_ctx=16384`, temperature 0,
`max_tokens=4000`, thinking off, and DSPy disk/memory caches off. The
in-process server uses a fresh synthetic journal per case. `probe.py` runs this
one case, and can be invoked from the repository root with Ollama and hledger
available:

```sh
PYTHONPATH=packages/tally-server/src:packages/tally-connectors/src:packages/tally-core/src:packages/tally-agent/src \
  TALLY_147_REPORT=/tmp/tally-147.json uv run python packages/tally-agent/eval-evidence/issue-147/probe.py
```

The guard does not increase the shipped 16k default. Raising it to 32k can
accommodate this fixture but increases model context memory, chiefly the KV
cache, and still leaves larger observations unbounded. Large simple bulk
inspection pages are compacted for the agent while retaining exact IDs,
revisions, accounts and amounts. A completed batch's full arguments/results
stay in the returned audit trajectory but are summarized in the model's next
prompt. Complex or still-oversized observations fail closed before inference;
the guard also rejects a provider response whose evaluated prompt count is
substantially below the request estimate. The evidence is one uncached before
sample, three uncached guarded samples, and deterministic boundary tests; it is
not a reliability rate.

At the merged code head `8c82856`, `make test` passed 945 Python and 27 Rust
tests. The CI Ruff check and `git diff --check` passed. No tool name, argument,
or docstring in `tally_core/tools.py` changed, so this branch does not require
prompt re-optimization. The broader uncached model evals remain model-dependent;
the issue's persisted bulk case is independently checked in the reports above.
