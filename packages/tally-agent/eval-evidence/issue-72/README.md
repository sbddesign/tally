# Exact source-ID validation — issue #72

All data is synthetic. Every question runs against a fresh in-process Tally server; quote refresh uses a deterministic outage stub. No production books or financial-provider credentials were used.

## Model and reproduction

Ollama `gemma4:e4b-it-qat` (`ee6656371218`), temperature 0, max_tokens 4000, context 32768, thinking disabled, one worker. Dependency versions are in `optimization.json`. DSPy may reuse cached completions, so timings are not cold-inference benchmarks.

```sh
export TALLY_AGENT_PROVIDER=ollama
export TALLY_AGENT_MODEL=gemma4:e4b-it-qat
export TALLY_AGENT_API_BASE=http://127.0.0.1:11434
export TALLY_AGENT_TEMPERATURE=0
export TALLY_AGENT_MAX_TOKENS=4000
export TALLY_AGENT_NUM_CTX=32768
export TALLY_AGENT_THINK=0
uv run tally-agent optimize --budget 40 --threads 1
uv run tally-agent eval --split test --threads 1
uv run python packages/tally-agent/eval-evidence/issue-72/run_probes.py selected
```

There are 112 cases: 45 train, 34 validation and 33 test. The original failing questions and expectations remain unchanged. The five focused probes overlap train/validation. The test split informed earlier development in issue #60, so these are regression measurements, not new unbiased generalization estimates.

## Selected result

| Prompt | 33-case score | Perfect cases |
| --- | ---: | ---: |
| Old saved prompt (`baseline.json`) | 91.27% | 29/33 |
| Selected current-tool seed (`first-regression.json`) | 90.06% | 29/33 |

The selected prompt passes **all five source-ID probes** (`first-probes.json`). The three imports each add exactly one transaction with the full original ID and correct complete postings: the explicit mixed-case/punctuation ID, original millisatoshi case and original satoshi case. Ambiguous and missing-prefix requests ask for clarification and write nothing. Offline integration tests separately verify altered-ID refusal, no retry/fallback after refusal, exact punctuation/case, deduplication, prior successful receipts and concurrent contexts.

Two regression cases changed. Phoenix improved from 0.4 to 1.0: the selected prompt writes exactly the requested ID, 1,000-sat principal and 8-sat fee, without an extra posting. The forecast question dropped from 1.0 to 0 because it called `refresh_bitcoin_price` without a refresh request. The outage stub prevented a write; a working provider could update the saved valuation. This is an undesirable tool choice tracked in #100, not a pass. The three other misses are unchanged: unsupported feed connection, Bitcoin setup handoff and missing manual-account CSV handling.

`posting-checks.json` also checks the complete persisted postings via hledger; `check_candidate.py` reproduces those checks together with the bounded correction criteria. The selected seed itself does not pass the correction criterion for forecasting, which is why #100 remains open.

The old prompt's Phoenix entry had the correct ID and wallet/fee amounts, but only 1 sat in tips plus 999 sat in an invented unclassified expense. Its 0.4 score reflects a missing fact in the answer; the case's journal-fragment checks did not detect the wrong principal/additional posting. Treat it as an incorrect write, not just a wording miss. The old sat-fee probe also doubled the total and invented a posting. Those findings and stronger effect checks remain in #92. Successful examples here do not establish general amount/account correctness.

## Optimization and bounded correction

`optimization.json` records source `fd48491`: 40 requested metric calls, 43 actual, 34-case validation 92.7059%. GEPA retained the current-tool seed. Its proposed mutation tied the parent's sampled score and was rejected; **no optimization gain is claimed**.

One additional manual seed clarification made reports read-only, allowed saved-price refresh only on explicit request and finished forecasts without tools. Before running, the acceptance rule required forecast and Phoenix scores of 1.0, no other case dropping, and all five probes passing. The forecast improved, but the Bitcoin-share answer dropped from 1.0 to 0.25 by confusing one BTC's price with the user's holdings value. The experiment was intentionally stopped after 24 completed cases because it had already failed the rule. No complete aggregate or five-probe result is claimed for that candidate. `corrective-partial.log` and `corrective-attempt.json` preserve the evidence.

The correction was rejected and the completely evaluated seed restored. `final-selection.json` records the decision. No third tuning round was attempted.

## Provenance

- `old-prompt-probes.json`: source `50fdafc`, old prompt; one altered-ID attempt was blocked before writing, while another preserved the ID but wrote incorrect amounts.
- `baseline.json`: source `0d9152a`, old prompt SHA-256 `d1a55988b833ebbb818285d8a0b9f65f57a2550f949b2935a92c2d99b9a2fd18`.
- `first-regression.json` and `first-probes.json`: source `6985b33`, selected prompt SHA-256 `2eeb71461e18b6835275cf140ddf5617eff5568e4fc4034332ca1313467e2abf`.
- Regenerated/live manifest: `2a6364b66146a2af27810ae8a17c53d7c73d03f727dd15f29493227749a98c4a`. The old saved prompt had a stale digest; the committed default prompt now has a matching-manifest test.
- Prompt artifact `e2d03d0` was cherry-picked unchanged as `f82298c`. `6985b33` additionally narrows incidental statement/sync matching. `guard-comparison.json` verifies identical ID/intent contexts for every test question at baseline and final code; the enforcement after context initialization is otherwise unchanged. Every evaluation question has empty history.
- Rejected correction: source `5560627`, prompt SHA-256 `d4d2e7125d0d25b349a0e8ef28dc18053b53c7b2b7cdfdcdff3c3bae1a62d8e7`. It was a mechanical serialization of a manually clarified seed, with no additional GEPA search or validation score claimed.
- Final runtime source and prompt are restored byte-for-byte to the evaluated `6985b33` state; later commits retain evidence and documentation.

## Boundary

The hard check is literal equality between `import_transaction.ext_id` and an ID extracted from the current human request, before HTTP. Use `ext_id="source:original-id"` for a reliable handoff. Implicit token selection and import intent are phrasing heuristics: ambiguous prose, alternate wording and incidental words can evade a fallback restriction or cause a false refusal. Only strict import/ID vocabulary carries that restriction into history; wider action phrases affect the current message. Historical IDs never authorize a write.

The runtime does not validate arbitrary financial semantics, repair existing IDs, or add this local request context to external MCP/HTTP clients. The server deduplicates repeated exact IDs independently of the prompt. Do not infer unattended-import readiness from this source-identity improvement or its aggregate scores.
