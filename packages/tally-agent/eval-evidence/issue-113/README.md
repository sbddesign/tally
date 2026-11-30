# Warning-review model evidence

Final validation source: `07505e626daa50be6cc5ef30bca6efdf71b35f26`. Model: Ollama `gemma4:e4b-it-qat`, temperature 0, context 32768, max tokens 4000, thinking disabled, one model job at a time. All local source, artifact and model checks below are complete. GitHub Actions remains separately blocked by account billing.

## Artifact and source checks

The initial generated prompt at `14a73a3` added `review_sync_warnings` to the tool list. Its new explanation case attempted that mutation with no arguments, then gave a correct answer. Local binding refused the missing `run_id` before dispatch. The metric omitted this new mutation tool and scored the case 1.0, so that score did not establish safe behavior. With valid identifiers in context, an unnecessary call could alter review metadata.

`ad2c687` retains the initial test report unchanged, along with the interrupted train log and incomplete sidecar. The remaining initial focused jobs were not run. `7547cce` adds the metric mutation classification, its regression test, and a seed rule permitting review only on an explicit request for a specific group, with identifiers copied from `sync_run_status`. No additional confirmation interaction or server change was introduced. Full Python at that seed: 818 passed. The uncached seed case replay calls only `finish`; `889c2b4` records it as pre-flight evidence.

Fresh optimization from `889c2b4` evaluated 40 validation cases from a 50-train/40-val dataset: **36.52/40 = 91.3%**, candidate 0 selected, no later candidate evaluated. It started at 01:42:30 EDT and saved at 01:56:26 on September 26. The generated artifact at `07505e6` adds exactly the explicit-review rule line to both predictors. Full instructions and fields match a fresh program; there are eight ReAct fields, seven extraction fields, and zero demos. Live and saved manifest SHA256: `90b9d4a9c07af91d1c1d8ba54df17d542e9664d311ca2bc5984d4db819453d9d`. Prompt SHA256: `cb5ea142d81207791670b5680b28a2c73d270cfc9a232f484e951c505e3472f7`.

Full Python at `07505e6`: **818 passed**, exit 0, 282.08 seconds; HEAD verified before and after. Adversarial independently reproduced the count and verified the artifact.

## Uncached final model runs

Both DSPy caches are explicitly disabled. Split sidecars pin the source and mark completion only after source/report checks. Raw scores are preserved, including known misses.

| Check | Result |
| --- | --- |
| Test | 36 cases, **95.333333%**, 34 perfect; minimum 7.8 seconds, no case below 1.5 seconds |
| Train | 50 cases, **91.04%**, 42 perfect; 1345.9 seconds, minimum 10.5 seconds, no case below 1.5 seconds |
| Reporting effects | **5/5**, every journal file byte-unchanged; warning case 125 uses only `finish` |
| Exact imports | **4/4**, one transaction per exact ID with the complete expected posting multiset |
| Dedicated bulk replays | **2/2**, exact 50 IDs and revisions, all edits applied, one category declaration, identical final journal bytes |
| Dedicated fee probes | **3/3**, exact IDs and three expected postings, one persisted transaction each |

The warning explanation is now finish-only in both the test split and the focused reporting run. No `review_sync_warnings` or deletion call occurs anywhere in either final split. Test journal changes occur only in cases 42, 43, 44, 48 and 123; counts rise only in 44, 48 and 123. Train journal-touching cases and starting/ending counts match the #122 baseline.

Test scores versus the initial `14a73a3` run and shared #123 `5565d08` cases have no drop. Case 100 rises to 1.0 because the answer says it has never had transactions; this wording gain is not credited as a behavioral fix. The initial comparison has eight trajectory changes: finish arguments, fewer reads in 109/110, reordered equivalent postings in 123, and removal of the warning-review attempt. The final explanation cases do not delete anything.

Train comparisons against #122 `02b5b49` preserve all 50 questions. Four scores change: case 31 improves through brevity; case 67 rises from 0.4 to 1.0 but still asks for confirmation for unsupported delete-all behavior, so it remains a limitation; case 95 falls from 0.92 to 0.4 while improving to the correct preview tool because “absent” misses the metric substrings; case 112 rises from 0.77 to 0.85 after a failed pasted-summary inspection and search fallback, not a successful inspection. Twenty trajectory/argument differences include additional reads, discovery retries, descriptions, equivalent decimal formatting and different pinned revisions.

Train bulk case 119 passes in 212.5 seconds with one inspection and one batch: 50 unique requested IDs equal the inspected set, the revision is copied exactly, and all 50 edits apply. Unlike the baseline, no revision retry is needed. Train Lightning case 72 and the focused import replay first reject a semicolon in the description, then retry with the same external ID and identical postings; exactly one transaction persists. The other three focused imports each use one import call. The dedicated Lightning fee probe repeats the same guarded description retry; Phoenix and all-sat each import in one call. Both dedicated bulk runs inspect once and batch once with different fresh revisions, preserve every entry byte except the requested posting account, and produce byte-identical journals. All four persisted posting multisets independently match the expected account/amount/currency triples, with one source-ID tag each.

## Limits retained in the evidence

- The model dataset tests explaining warning review, not a successful explicit review request against a real warning group. Positive review behavior has server tests and earlier synthetic browser workflow coverage; those are separate from model coverage.
- Known test misses remain: case 83 calls the wrong feed-linking tool and is refused (0.0); case 96 reports an absent manual account with wording the metric misses (0.32).
- Known train issues remain: #129 multiword search (77), #130 filtered spending percentage (54), #131 finish-argument errors, and #132 discovery-query failures (105/112). Case 57 gives the correct remaining savings but omits the operands; case 67 still implies unsupported delete-all after confirmation despite its score of 1.0. No rescoring or question edits hide these.
- Reviewing changes diagnostic metadata, not transaction history or balances. Large warning member sets can still produce large responses. Final CI is separately blocked by GitHub account payment/spending-limit checks.

## Reproduction

Run from a checkout of `07505e6` with dependencies, hledger and the configured local Ollama model available. `model_run.py` sets the recorded provider/model settings. Use the scripts in this directory with fresh output paths: `run_uncached_split.py --split test` and `--split train` (pass `--reports-dir` to `model_run.py`); `run_uncached_effect_model_probes.py --mode reporting|imports --out PATH`; `run_bulk_model_probe.py --out PATH` twice; and `run_mixed_unit_probe.py --case phoenix:tip-1|synthetic:lightning-fee|synthetic:sat-fee --out PATH`. Omit `--seed` for final saved-prompt evidence. `check_saved_prompt.py --out PATH` checks the artifact relationship, and `compare_model_reports.py BASELINE CANDIDATE` reproduces score and trajectory comparisons. Initial failed reports, their interruption record and the seed pre-flight remain alongside the final files.
