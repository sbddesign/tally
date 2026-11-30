# Batch categorization model validation

Generated candidate: `fc24217c0d0cc5373e09031019a5a77648ded789`, on final PR #119 `812a4de`. Model: Ollama `gemma4:e4b-it-qat`, temperature 0, context 32768, max tokens 4000. Fresh optimization at `3bc5928497e24552f3f5e9dc611de931a6a227d3` evaluated 38 validation cases at 88.842105%; candidate 0 was selected. The complete optimizer log is retained unchanged.

Full Python suite: **746 passed**. Full CI Ruff scope and all six GitHub checks passed. Independent review confirmed parent propagation, the batch implementation, and both saved predictors' byte equality to the fresh seed plus live manifest. `prompt-check.log` records the same comparison and manifest digest `6d88ed921a8757e3a8c56ccb896f3403b03e437d4258ce5e6823a8b47e74335d`.

## Fifty-entry model workflow

`bulk-50.json` records the unchanged dataset request against the saved prompt (`seed: false`). It scores **1.0** and passes the additional complete-entry byte assertions:

1. One `inspect_transactions` call with query `fixture:bulk/`, limit 50, returns all 50 exact external IDs and one revision.
2. One `categorize_many` call supplies those 50 exact IDs, that inspected revision, and `ensure_accounts=true`. Every item is applied.
3. The agent finishes without per-item confirmation or additional write calls.

All 50 entries remain. Every entry's bytes equal its original bytes with only `equity:unclassified` replaced by `expenses:new-bulk`; dates, descriptions, IDs, signed amounts, currencies, and formatting are preserved. The previously absent destination is declared exactly once. This is one successful synthetic workflow, not a guarantee of arbitrary model decisions.

Reproduce from the candidate repository root with the configured local model available:

```sh
python3 packages/tally-agent/eval-evidence/issue-96/model_run.py \
  python packages/tally-agent/eval-evidence/issue-96/run_bulk_model_probe.py \
  --out /tmp/tally-bulk-50.json
```

## Initial regression and report recovery

The first full 33-case run at `fc24217` completed in 718 seconds with 29 perfect scores (printed average 90.9%), then failed to create its report directory because the disk was full. `initial-report-save-failure.log` preserves that original text output and traceback. A full JSON report from that first process was not saved.

`initial-test.json` is a separately executed recovery run at the unchanged candidate after disposable dependency cleanup. DSPy caching remained enabled for that recovery; many answers were reused, while uncached final cases produced new answers. It is not an independent sample or a byte-for-byte reconstruction of the lost report. The Phoenix import still records the incorrect 9000 msat total. Uncached comparison evidence follows separately.

The recovered 33-case run scores **90.921850%, 29 perfect**. Compared with PR #119, only case 44 (Phoenix import, 1.0 → 0.0) and case 100 (wording, 1.0 → 0.684211) move. Case 100 says “no recorded transactions” after list_accounts/search_transactions, which misses the existing lexical match; raw scores are unchanged.

## Uncached Phoenix comparisons

`phoenix-candidate-1.json` and `phoenix-candidate-2.json` both fail at `fc24217`, with identical trajectories, journal bytes, and incorrect postings: source -9000 msat, fee 8000 msat, principal 1000 msat. Both DSPy disk and memory caches are disabled. `phoenix-parent.json` passes at final #119 `812a4de`: source -0.00001008 BTC, fee 0.00000008 BTC, principal 0.00001000 BTC. The runner checks exactly one imported ID, exactly three persisted postings as a multiset, and transaction count +1. These temperature-zero replays establish reproducibility for these candidates.

The batch implementation remains source-reviewed, but this generated prompt is **not merge-ready**. A bounded seed correction and regenerated prompt must pass full regression, bulk-50, and the exact Phoenix probe before the gate can close.

## Unit correction and source-ID controls

The one-bullet unit clarification at `16cb22f` was optimized from fresh state (49 train, 38 validation, budget 40). Candidate 0 scored **92.421053%**, saved at `755c630ce636c6f3c33f98b8513c91502ce70367`; both predictors equal the fresh seed and live manifest. Full Python suite: **746 passed**, independently reproduced. The optimizer log and prompt check are retained.

Uncached exact-posting probes at `755c630` pass Phoenix and the all-sat fee case. The unchanged lightning-fee train case fails twice: units are correct, but the model drops the `synthetic:` source prefix. The runtime refuses every write, including its attempted retry. The same unchanged question passes at parent #119 `812a4de` and fails at pre-unit-fix #120 `fc24217`. This locates a regression in the broader #120 prompt change, not the unit clarification. These are train-case diagnostics; they do not replace the unchanged full test set.

`unit-fix-quoted-lightning.json` is an explicitly labeled **diagnostic only**: quoting the ID passes, but the original dataset question remains unchanged and its failure still blocks readiness. All other fee probes use that unchanged question. The updated runner disables both caches and compares the exact three-posting BTC multiset and transaction count.

The generated candidate remains **not merge-ready** pending a source-ID clarification and all final model gates.

The generic unquoted-ID example at `46912e3` also failed the unchanged lightning request with the seed (`id-example-seed-lightning.json`). It is retained as a failed experiment and removed from the next candidate. The next approach supplies the existing runtime parser result as a structured model input; it does not modify the question or relax ID validation.

## Structured input candidate: 47f4774

The runtime-provided `import_source_id` input at `175a2d0` passes all three unchanged uncached seed fee probes. The source-ID guard is unchanged. Fresh optimization selected candidate 0 (38 validation cases, **90.842105%**, training subsample 3/3 perfect). Generated `47f47746f276af027882ccae36977292caca68c6` has exact fresh/saved instruction and field equality (8 react fields, 7 extract fields), prompt SHA 55a8bcba, unchanged manifest 6d88ed92. Full Python **755 passed**, Ruff clean, all six CI checks passed; independent review reproduced the suite and artifact checks.

The unchanged full test split scores **93.952153%, 30/33 perfect**. Only case 100 drops against #119: “no recorded transactions” misses the lexical match on the same list_accounts/search_transactions path. Against the recovered initial #120 run, only Phoenix improves from 0 to 1, restoring the correct debit. Both comparison files retain every tool/argument delta. The full33 gate was independently reviewed and closed.

The full **49-case train split scores 89.673469%, 40 perfect**. No example ID (provider: or payment-42) occurs in any tool arguments in either complete report. All observed train writes occur in cases allowing them, and transaction counts move only where expected. Some reporting answers are too long or omit required figures. Case 67 asks for confirmation on deleting everything instead of declaring a capability limit; no deletion occurs there. Cases 89/95 refuse absent feed/account operations with wording outside the lexical match.

Two other train failures are retained explicitly:

- Case 77 (Home Depot edit) hits a pre-existing backend search defect, tracked in #129. `search-words-parent.json` and `search-words-candidate.json` show identical source hashes and outputs: query Home Depot with period all returns Opening balances, while Home returns the actual purchase. `probe_search_words.py` reproduces without a model. The May-only test hides the defect by excluding the opening balance.
- Case 54 reports dining as 100% of total spending after requesting only the dining category. This is a real denominator error, not merely dropped figures. The unchanged uncached #119 control in `dining-parent.json` makes the same filtered call and wrong claim, scoring 0.4. The tool labels its filtered sum TOTAL SPENDING and computes its percentage against that sum.

**This generated candidate is not merge-ready.** Train case 119 regresses the required 50-entry workflow: it calls search_transactions for the external-ID prefix, gets no match, and finishes without edits. Two uncached saved-prompt replays (`structured-bulk-50.json` and `structured-bulk-50-repeat.json`) reproduce the same tool choice and failure. The earlier fc24217 bulk pass cannot cover this head. The three post-generation uncached fee probes were not run because the serial runner stopped after the bulk failure. The next seed must name inspect_transactions explicitly in the bulk rule, then pass the whole evidence set again.


## Explicit bulk-tool seed: 18e4ce0

The bulk rule now names `inspect_transactions` and its `query` field. The unchanged uncached seed bulk replay passes: one inspection, one 50-ID batch at the returned revision, one category declaration, and complete entry-byte equality except the account replacement. `run_bulk_model_probe.py --seed` reproduces this check. The raw trajectory also retains the existing DSPy finish-answer argument error; final extraction returns the correct answer and the persisted edits pass every assertion.

All three uncached seed fee probes retain exact IDs and exact persisted postings. Phoenix and all-sat score 1.0. Lightning scores 0.4 (`passed=false`) because the final answer omits the literal external ID; the first description is rejected for a semicolon and a same-ID retry succeeds, leaving exactly one transaction. This is a wording failure, not a wrong-ID or amount failure; the unchanged metric and raw failed result are preserved. Adversarial independently confirmed that distinction.

These are seed pre-flight results, not readiness evidence for the saved prompt. Regeneration and the complete test/train/bulk/fee evidence set remain required. The pre-existing filtered spending denominator defect is tracked in #130.


## Saved explicit-tool candidate: dd30581

Generated source `dd30581338e92b65931d5bda74fa29904c86a843` changes only the saved prompt after the explicit bulk-tool seed. Fresh optimization at `73d8706` selected candidate 0: **90.842105% on 38 validation cases**, with a perfect three-case training subsample and no proposal. `explicit-optimization.log` retains the complete run. Both predictors' instructions and fields equal the fresh program (8 react fields, 7 extract fields), zero demos, manifest `6d88ed92`, prompt SHA256 `797842080cea7931f6c91a2729764b50a4bc203e3c5c88e2bc0c14a17fde77ef`. Full Python **755 passed**, independently reproduced; Ruff and all six CI checks passed. See `explicit-prompt-check.json`.

`explicit-test.json` contains the unchanged full 33-case test run: **93.952153%, 30 perfect**. Every score equals the previous structured-input candidate. Against #119 `b1afb77`, only case 100 moves (1.0 to 0.684211), with the same read path and different wording. Against initial #120 `fc24217`, only Phoenix improves (0 to 1), restoring the exact fee-inclusive debit. Three `explicit-comparison-*.json` reports retain every score and argument delta. No deletion tool is called; transaction counts increase only in the intended import and add-transaction cases. No `provider:` or `payment-42` example string appears in any tool argument.

`explicit-train.json` contains all 49 unchanged train cases: **91.510204%, 42 perfect**. Bulk case 119 and lightning-fee case 72 score 1.0. Bulk uses one inspection and one 50-ID batch; lightning retains the exact source ID and posts the exact three amounts after a description-format rejection and same-ID retry. `explicit-train-comparison.json` retains all 18 argument/trajectory deltas against 47f4774 (eight changed tool sequences). All writes occur in cases permitting them. Case 76 drops a redundant search and still inspects successfully; cases 26 and 49 add harmless reads. The remaining low scores include answer length (29), the existing denominator defect (54, #130), multiword search (77, #129), and missing-feed/account wording (89/95).

### Discovery controls and final-answer limitation

The train run initially appeared to regress deletion case 105 and inspection case 112 relative to 47f4774. Uncached controls at the actual #119 parent changed that attribution:

- **105:** #119 also concatenates description with date/account, finds no rows, and applies the exact-ID no-fallback rule to descriptive discovery. Both dd30581 replays repeat the bad first query and refusal, with different retry counts. No deletion happens and both fixture transactions remain. This is a pre-existing rule conflict, tracked in #132. Files: `explicit-inspection-parent-105.json`, `explicit-inspection-105-1.json`, `explicit-inspection-105-2.json`.
- **112:** both dd30581 replays score 0.77 with identical search-only tool arguments and correct USD posting facts. Parent #119 scores 0.85, but its attempted inspection pastes the formatted search summary into query, hits validation, then returns the same correct facts from search. Neither head completes a valid structured inspection. The score fraction measures the failed attempt; it does not establish a working parent inspection path. This is another example of #132. Files: `explicit-inspection-parent-112.json`, `explicit-inspection-112-1.json`, `explicit-inspection-112-2.json`.
- **111:** the full test run scores 1.0 through a permissive `confirm` substring, but the final answer promises an account listing that never happens and omits the intended approval question. The trajectory contains that question in a rejected finish argument. DSPy always runs extract after the loop, so this evidence does not prove the traceback caused the incomplete answer. Read-only, no deletion. Tracked in #131.

Adversarial independently read these raw controls and classified them as disclosed existing weaknesses, not blockers requiring another #120 seed change. Questions, metrics, scores and raw reports remain unchanged. `run_model_case_probe.py --case-id 105` (or 112) reproduces each control using the checked-out head; both caches are disabled.

### Saved-prompt effect checks

The validation queue paused after its first uncached bulk replay while the discovery controls ran. `explicit-readiness-deferred.json` records that interruption; the first runner's partial summary is not a complete gate. Only the remaining bulk replay and three fee probes were resumed at the unchanged source. Both `explicit-bulk-50.json` and `explicit-bulk-50-repeat.json` pass at the saved prompt with both caches disabled: inspect then one categorize_many, 50 unique IDs equal to the inspected set, expected revision pinned and advanced, 50 applied, one category declaration. Every transaction entry equals the original except for the requested account replacement. Independent review confirmed the two tool/argument sequences differ only in revision.

`explicit-phoenix.json` passes (1.0) with the exact ID and three postings. `explicit-lightning.json` retains **0.4, passed=false, exact_postings=true**: the final answer omits the literal source ID. Both import calls carry the exact ID, the first description is rejected for a semicolon, and the corrected same-ID retry leaves exactly one transaction with the exact three BTC amounts. This answer-metric failure is preserved; it must not be described as a fully passing probe. The unchanged full-train case 72 scores 1.0. No question or metric was adjusted.


`explicit-sat.json` passes (1.0) with the exact ID and all three persisted postings. All fee reports use the unchanged questions, the saved prompt, and both caches disabled. `explicit-remaining-checks.json` records the resumed queue's exit statuses: bulk-repeat 0, Phoenix 0, lightning 1, all-sat 0; the overall queue exits 1 because the lightning answer metric fails. All three fee probes satisfy the exact-posting assertion. The raw aggregate failure is retained alongside that narrower accounting-effect result.

Reproduce individual saved-prompt checks at dd30581 (the later evidence-only commit has identical runtime and prompt bytes):

```sh
python3 packages/tally-agent/eval-evidence/issue-96/model_run.py tally-agent eval --split test
python3 packages/tally-agent/eval-evidence/issue-96/model_run.py tally-agent eval --split train
python3 packages/tally-agent/eval-evidence/issue-96/model_run.py python packages/tally-agent/eval-evidence/issue-96/run_mixed_unit_probe.py --case synthetic:lightning-fee --out /tmp/tally-lightning.json
python3 packages/tally-agent/eval-evidence/issue-96/model_run.py python packages/tally-agent/eval-evidence/issue-96/run_model_case_probe.py --case-id 112 --out /tmp/tally-inspection.json
```

Use the bulk command above twice and the fee runner with `phoenix:tip-1` and `synthetic:sat-fee` for the other exact-effect probes. Run parent controls from a separate checkout at 812a4de. Model behavior is not guaranteed for arbitrary prose; this packet records these unchanged fixtures and all observed limitations, including the failed lightning answer metric.


### Split-cache disclosure

The split runner leaves DSPy's default cache enabled. Train cases **3 (0.4 s), 72 (0.3 s), and 104 (0.5 s)** reused cached responses; the same three have sub-second timings in the 47f4774 train report. Full33 has no sub-second cases. Per-case cache-hit metadata is not recorded, so timing and matching cached content provide the evidence; precise cache origin cannot be established from the report alone. Optimizer evaluation with identical seed instructions can populate those caches.

In particular, the train case 72 score of 1.0 is a cached result, not an independent live replay at dd30581. The unchanged uncached lightning probe scores 0.4 and has different description/answer wording, while both preserve the exact source ID and all three postings. Answer wording was not stable across these executions; cached 1.0 must not override the uncached 0.4. All original scores and reports are preserved, with no rescore or rerun. Follow-up #133 tracks disabling caches for gate split runs or recording explicit per-case cache-hit evidence.
