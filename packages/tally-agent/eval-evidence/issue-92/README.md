# Exact persisted import model validation

Validation source is `01f7864dbfbd01c281492bd466e7c9778bb75d0a`, carrying final #122 evidence `9e2088b`. The own five-file layer is unchanged from the independently reviewed implementation. Its source, tests and saved prompt are byte-identical to `939ebb8` outside inherited evidence, where the full Python suite passed 788 tests. This layer changes the evaluation contract, not the agent tool manifest or seed; the inherited prompt is the generated #122 artifact.

The strengthened metric compares the entire persisted posting multiset by exact decimal quantity, currency and account, requires one transaction for the source ID, and rejects extra postings. It uses unrounded hledger CSV quantities. Fee-inclusive and fee-exclusive cases retain their original questions. The model must import through the same guarded server tools.

Both DSPy caches are disabled for the test split and focused import probes. The split sidecar records cache policy and source attribution. All results below are raw, unrescored reports.

## Initial failure retained

`initial-test.json` scores **91.440602%, 31/35 perfect**, 723 seconds, minimum per-case duration 7.9 seconds, both caches off. All 34 shared scores equal #122; new case123 fails without writing. `initial-imports.json` scores 2/4: lightning and all-sat pass the exact posting metric; both new USD cases123/124 fail without writing. The questions use unquoted assignments `ext_id=bank:inclusive-fee` and `ext_id=bank:exclusive-fee`. The existing literal-ID parser accepts quoted fields or standalone tokens, so both assignments yield no verified source ID. The guard correctly refuses the attempted import. The model also appends date prose to the inclusive ID; no altered ID reaches the server.

The failed reports are retained byte-for-byte, and neither questions nor metrics are changed. This head is not merge-ready: the intended exact-import workflows must be made runnable without weakening the identity guard. No new prompt or tool schema has been generated for this evidence-only commit.


## Fixture correction

The two impossible questions were introduced by this PR in 735b2d2, not inherited from the reviewed parent. They now quote their ext_id values using the documented explicit-field syntax. All amounts, accounts, expected effects, and metrics stay unchanged. A dataset contract test checks that every exact-import case supplies the identity the runtime guard accepts, preventing an unrelated syntax failure from making amount evaluation impossible. No parser, guard, seed or prompt bytes change. Unquoted assignment support is separately tracked in #135. Initial reports above retain the original questions and failures; final reports must be attributed to the corrected-fixture head.

## Corrected-fixture results at 5565d08

Full Python: **792 passed**, 287.25 seconds, exit 0, HEAD re-read unchanged; independent review reproduced the suite. The complete agent package also passed 143 tests before committing the fixture correction. Ruff clean.

`final-test.json`: **94.297744%, 32/35 perfect**, 711 seconds, minimum per-case duration 7.9 seconds, no sub-1.5-second cases. `final-test-cache-policy.json` records both caches off and completed source attribution. All 34 inherited scores equal #122 at 02b5b49. `final-test-comparison.json` is against that parent, not an attempt to compare the corrected question as though its bytes had never changed. The new inclusive case imports one transaction with exactly -103.25 / 100.00 / 3.25 USD. Existing 83/96/100 misses remain. Read-only deletion-question trajectories vary in listing calls and wording, with no deletion calls. Journal changes occur only for requested declarations, the Phoenix import, transfer, and new fee import.

`final-imports.json`: **4/4 at 1.0**, caches off, saved inherited prompt. Each case makes one import call under its exact source ID, adds exactly one transaction, and matches its complete expected posting multiset. The BTC cases retain mixed-unit precision; both USD cases persist exactly -103.25 / 100.00 / 3.25 dollars with no doubled total, extra leg, or duplicate payment. `final-checks.json` retains both runner jobs at exit 0.

Reproduction from this checkout:

```sh
python3 packages/tally-agent/eval-evidence/issue-92/model_run.py --reports-dir /tmp/tally-exact-import-test python packages/tally-agent/eval-evidence/issue-92/run_uncached_split.py --split test
python3 packages/tally-agent/eval-evidence/issue-92/model_run.py python packages/tally-agent/eval-evidence/issue-92/run_uncached_effect_model_probes.py --mode imports --out /tmp/tally-exact-imports.json
```

GitHub Actions did not start jobs at 5565d08 due to an account payments/spending-limit restriction (run 36219001670). This is separate from the passing local source and model checks; the PR remains draft until final-head CI can execute and pass. The original invalid-fixture failures remain in the initial files above.
