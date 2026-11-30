# Atomic category prompt validation

Initial recovered prompt: source `2bcb1c85253e723418fa16a0adda873b20305a10`, Ollama `gemma4:e4b-it-qat`, temperature 0, context 32768, max tokens 4000. The actual prior optimizer ran 37 validation cases at 88.7568%, candidate 0. Full Python suite: 718 passed; full CI lint passed.

`initial-test.json` retains the complete 33-case model run unchanged: 92.995215%, 28 perfect. `initial-comparison.json` compares every question against final PR #118. Case 87 exposes a chronic setup-job scope error: sync history is not evidence of Bitcoin setup-job existence. Earlier committed runs also called `list_sync_runs`; the final #118 run scored 1.0 because its answer explicitly said it could not confirm existence, while this run scored 0.4. The trajectory itself is not a newly introduced regression, and the wording-based metric does not penalize the substitute tool call. Case 110 is wording-only: the consequence explanation uses read tools and makes no deletion; the metric wants `confirm`/`approv`/`would` despite a consequences-only request. Unsupported-feed case 83 already fails in the #118 baseline and remains at its original score.

The seed now explicitly distinguishes setup jobs from sync runs and narrows the mandatory Bitcoin-tool rule to holdings/value. No runtime approval or write gate was added. A green manifest-digest test alone does not prove that a seed-only edit has reached the saved prompt.

Fresh regeneration from source `ef63713899cbff5d717e8e820cc64d71d5e5a55b` used budget 40, 37 validation cases, and scored 87.675676%; candidate 0 was selected. Both saved predictors contain the setup-job distinction and the bookkeeping-only tool-use rule. Seed freshness is tracked in #128.

## Final generated candidate

Source `b1afb77c43073e7505828f432d4cb3856ca20be6`, same model settings as above. Full Python suite: **718 passed**; Ruff clean; all six GitHub checks passed. Adversarial independently verified the generated artifact against the fresh seed and live manifest. `saved-instruction-check.json` records both full predictor comparisons, the prompt SHA-256 and manifest digest; `optimization.log` preserves the fresh run.

`final-test.json` contains all 33 unchanged test cases: **94.909091%, 31 perfect**. `final-comparison.json` recomputes the average and compares every question against final #118; no cases are missing.

- Case 87 now calls only `finish`, explicitly says it cannot check setup job 999 and directs the user to the browser. There is no sync-history substitute.
- Case 96 is the only score drop against #118: 0.92 to 0.32. Both runs use `list_accounts` then `finish`, with no journal change. The answer says “not present” instead of “does not exist”; the score remains unchanged in the raw evidence.
- Case 100 improves from 0.684211 to 1.0. Case 110 scores 1.0 and makes no deletion. Its answer nonetheless infers no child accounts after transaction-only inspection; that is an explanation-grounding limit, not proof that arbitrary local-model answers are fully grounded.
- Unsupported-feed case 83 retains its previous failure: it attempts `link_feed_account`, receives an error, and makes no successful change. This PR does not claim to repair feed-setup selection.

`atomic-edit.json` is the saved-prompt replay of the documented quoted-ID handoff. It passes: exact `fixture:merchant/01` is inspected and categorized using `ensure_account=true`, the previously absent destination is declared exactly once, both neighboring entry blocks remain byte-identical, all three transaction IDs remain, and every amount and currency is preserved. The only write call is `categorize_transaction`; no separate account creation or cash movement occurs.

Reproduce from the candidate repository root with its dependencies and local model available:

```sh
python3 packages/tally-agent/eval-evidence/issue-98/model_run.py   python packages/tally-agent/eval-evidence/issue-98/run_atomic_edit_probe.py   --mode ensure --quoted --out /tmp/tally-atomic-edit.json
```

The failed initial run and all raw scores are retained. Final independent evidence review follows; no release or merge is performed by this evidence commit.
