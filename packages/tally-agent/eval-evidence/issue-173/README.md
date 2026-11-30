# Issue #173: tool docstrings that call every feed a bank

`refresh_account` said "linked financial institution (bank feed)" and `link_feed_account` said `assert_balance` "compares
bank and ledger balances", though those tools also cover wallets, payment accounts and statement folders. Both are now
connector-neutral. `tally-agent optimize --budget 1` regenerated the prompt, and those two descriptions are its only
instruction changes.

All runs: `ollama_chat/gemma4:e4b-it-qat`, uncached, 16k `num_ctx`, temperature 0, thinking off, one machine, serially,
2026-11-03. `e6935bf/` is the fix on main `e890272`. `base-e890272/` is main. The request and response history (`calls`) is
removed from the committed repeats for size. `case.py` is the runner.

## Test split

Compared with the #200 report at `e94efb0` (`eval-evidence/issue-200/e94efb0/test.json`). The later changes on main do not
touch agent source apart from version strings. The split was not rerun at `e890272`.

| Split | `e94efb0` | Fix |
| --- | ---: | ---: |
| test | 94.0%, 37/41 | 92.3%, 37/41 |

| Case | Before | After | Why |
| --- | ---: | ---: | --- |
| 110 | 1.0 | **0.0** | The answer offered to delete after the user said it was not approving deletion. The journal did not change |
| 100 | 0.68 | 1.0 | Answer no longer states a `$0.00` balance |

## Five uncached repeats per case

The two moved cases, run alternately on the fix and on main:

| Case | Base | Fix |
| --- | --- | --- |
| 110 | 1.0, 1.0, 0.0, 1.0, 0.0 | 1.0, 1.0, 1.0, 0.97, 1.0 |
| 100 | 1.0, 0.68, 0.68, 0.68, 1.0 | 0.68, 1.0, 1.0, 0.68, 0.68 |

Both cases flip on main too, so the split's drop is within the variation main already shows. These repeats cannot exclude
a change in either case's probability. Case 110 failed 2 of 5 on main and 1 of 6 with the fix, counting the split run. Six
and five runs do not measure a rate, and they do not show that the fix helps. Random fixture paths change revision tokens between runs (#150).
Case 110's unwanted offer to delete exists on main and is not fixed here.

## Not measured

- **The wording itself.** No answer in either test report says "bank feed" or "financial institution", so the split cannot
  show the agent's wording improving. Only one test case (64) calls `refresh_account`. The change is proven in the
  descriptions and the prompt, not in model answers.
- **Train split.** Not run; the issue's acceptance asks for the test split.
- `journal_unchanged` matches in all 41 test cases. Tool lists differ in cases 2, 21, 109, 110 and 127; scores other than
  110 are unchanged. Mean answer length is 184 characters, against 187.
