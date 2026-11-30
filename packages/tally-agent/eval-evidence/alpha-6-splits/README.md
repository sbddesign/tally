# Alpha.6 split evidence

Full uncached splits, one run per case: `ollama_chat/gemma4:e4b-it-qat`, 16k `num_ctx`, temperature 0,
thinking off. Run on 2026-11-03 at `61c8c0e`, which is `56aad51` plus two eval-only commits (`evals/dataset.py`,
`evals/harness.py`) that add cases 132 and 133. The reports are unedited; their `tools_manifest_sha` is `648f5287…`.

| Split | Use in notes | Raw report |
| --- | ---: | ---: |
| Test | 95.8%, 38/41 perfect | 96.0%, 40/43 |
| Train | 97.3%, 45/51 perfect | same |

Cases 132 and 133 are not on main, so they are excluded from the test figure. Both scored 1.0, and case 133's 1.0 was
a false answer, so do not quote the raw 96.0%. To recompute, average `results[].score` for every test case except those two.

`packages/tally-agent` and `packages/tally-core` have no changes from `56aad51` to `929e075`. Scores use the #232 evaluator, so they
are not comparable with alpha.5's reports.
