# Source-seed freshness evidence (#128 / PR #141)

Actual GEPA generation ran at `ee3d952` with budget 40, selecting candidate zero after the initial 40 validation cases. The saved prompt commit `dca0246` changes only metadata: `source_seed_sha` is added; predictor instructions and fields are identical. `prompt-check.json` independently compares both predictors and every field against the live seed at `469f620`. No stale artifact was manually stamped.

At `469f620`, the full Python suite passed 856 tests and all six CI checks passed (run 36257899935). Fresh full-model runs use `ollama_chat/gemma4:e4b-it-qat`, temperature 0, max_tokens 4000, thinking off, memory/disk caching disabled. Both reports retain the exact source hash, configuration, original questions, raw answers, trajectories, scores and checked effects.

- `test-16k.json`: 35/37 perfect, 95.46%; every per-question score matches the retained Alpha 3 report.
- `train-16k.json`: 42/50 perfect, 89.88%; the only changed per-question score is case119 (bulk50), from 1 to 0. The remaining failures include the search, dining percentage and discovery issues addressed by later stack layers. They are not hidden or rescored here.
- These two runs use the product default 16,384-token context. The historical comparison reports in issue-110 used 32,768 tokens, so these are descriptive comparisons, not isolated causal comparisons of source changes.
- At 16k, bulk119 inspects the 50 records, loses the requested workflow, makes no `categorize_many` call, and falsely claims success. Its journal is unchanged. `train-16k.log` retains the malformed model response and adapter failure.
- `bulk-32k.json` is a fresh same-head control using the established 32,768-token setting. It passes the exact inspected IDs/revision, one batch, one declaration, and all 50 entry bytes with only the requested account substitution. The local Ollama status also reported context_length=32768 during this run. This supports a context-limit explanation; it does not make the product's unchanged 16k default safe for bulk50. That limitation is separate from this metadata-only change and must remain visible.

Reproduce from the repository root (configured local Ollama model and hledger required):

```sh
TALLY_AGENT_NUM_CTX=16384 uv run tally-agent eval --split test
TALLY_AGENT_NUM_CTX=16384 uv run tally-agent eval --split train
TALLY_AGENT_NUM_CTX=32768 uv run python packages/tally-agent/eval-evidence/issue-110/run_bulk_model_probe.py --out /tmp/tally-bulk-32k.json
```

`test-comparison.json` and `train-comparison.json` preserve changes against the historical raw reports. Full split reports contain checked effects and journal_unchanged, not complete journal bytes; the focused bulk report supplies the complete entry-byte comparison. Subsequent stack regressions use explicit 32k to match the established acceptance configuration. The failed 16k evidence remains unchanged.

Ollama log audits are retained beside each run: optimization0 truncations, test16k0, train16k5, bulk32k0. Each event in the failed train window reduced a 20–21k-token prompt to8,195 tokens. The audit script stores timestamps and token counts only, not unrelated prompt contents. This confirms silent provider truncation, so the16k train run is a retained failure rather than a clean model measurement. The32k control has no logged truncation. All subsequent evidence runs are audited over their recorded time windows too.

The v2 audits additionally parse local-time GIN request lines, require log coverage through the end of the run, and retain chat counts and context-slot sizes. The original audits remain for comparison. The helper rejects lagging and rotated log fixtures; its IANA log timezone is explicit. For a final job with no later log activity, obtain a later read-only /api/ps request after the next second before auditing, since GIN timestamps have one-second resolution. The v2 audit does not turn the failed16k train into a clean run: its five truncations remain. The separate product limitation is tracked in #147.
