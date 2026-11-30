# Issue #202: omitted categorize arguments and wrong writes

Case 117 asks to move one Amazon purchase from `expenses:household` to a new `expenses:household:online`. On main,
omitting `from_account` or `expected_revision` produced misleading errors, and the model sometimes then rewrote the
entry with wrong commodities.

Everything in `62afccd/` was run serially on one machine, 2026-11-03, at `62afccd` on main `408837c`, with
`ollama_chat/gemma4:e4b-it-qat`, temperature 0, thinking off, 16k `num_ctx` and both DSPy caches off for the repeats.
Every run and both reports record `62afccd`. The request and response history (`calls`) is removed from the committed
runs for size. Local paths are redacted in `summary.txt`.

## Case 117, 20 uncached runs (`62afccd/case-117/`)

`strict.py` scores each run's final journal against its own starting journal; `strict-output.txt` is its output.

| | `c868356` (omitted-argument refusal) | `0c71e9a` (plus real-leg refusal) | `62afccd` (final) |
| --- | ---: | ---: | ---: |
| Correct | 19 | 19 | **20** |
| Wrong write | 1 | 0 | **0** |
| Nothing written | 0 | 1 | 0 |
| Runs with an omitted-argument refusal | 4 | 7 | 6 |
| Runs with a real-leg refusal | 0 | 0 | **1** |
| `update_transaction` used | 0 | 0 | 0 |

- **`c868356`'s wrong write** moved the Visa posting to the category. It balances, so hledger accepted it.
- **Run 16 at `62afccd` made that same mistake and was stopped.** It sent `from_account=liabilities:credit-card:visa`, got
  the real-leg refusal, moved `expenses:household` on its next call, and finished correct.
- **The move happens about 1 in 100 runs**, so these repeats do not show the rate fell. The refusal stops the write when
  the move happens; it does not make the model pick the right posting.
- **20 of 20 versus 19 of 20 is not a measured improvement.** The miss at `0c71e9a` was a search that found nothing, on a
  path these commits do not touch.

`c868356` and `0c71e9a` runs are not committed; their columns come from the same script over local runs.

## Splits (`62afccd/test.json`, `62afccd/train.json`)

| Split | Score | Perfect | Below 1.0 |
| --- | ---: | ---: | --- |
| test | 94.0% | 37/41 | 83, 96, 100, 129 |
| train | 96.8% | 46/51 | 15, 29, 89, 95, 130 |

Every per-case score, tool list and `journal_unchanged` matches `0c71e9a` on main `0ec4433`, so #205's sync and delete
output did not move these splits. Answer text differs in 12 cases with the same scores.

At `c868356` the test split was 94.8% (38/41). The drop since then is case 100, a read-only question: the answer said "no
recorded transactions" and the check wants "no transactions". Split reports keep no final journals, so wrong writes
there rest on the metric, not the strict check.
