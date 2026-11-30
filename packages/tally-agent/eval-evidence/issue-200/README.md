# Issues #200 and #151: answers that drop requested facts

"Give a short, direct answer in one or two sentences" made the model leave out what was asked for. The seed rule now
says to include everything the request asks for, with a breakdown naming every category and an import stating its exact
external ID, and to stay short otherwise. `tally-agent optimize --budget 1` regenerated the prompt (candidate 0, validation
0.954). Both predictors' instructions differ from main only by that rule.

All runs: `ollama_chat/gemma4:e4b-it-qat`, uncached, 16k `num_ctx`, temperature 0, thinking off, one machine, serially,
2026-11-03. `e94efb0/` is the fix on main `ed8328a`. `base-ed8328a/` is main: cases 15, 130 and 72 ran at `ed8328a`, and
case 73 ran at `e476efd`, whose agent source differs only in the version string. The request and response history
(`calls`) is removed from the committed runs for size. Local paths are redacted in `summary.txt`. `case.py` is the runner.

## Five uncached repeats per case

| Case | Question | Base | Fix |
| --- | --- | ---: | ---: |
| 15 | Spending breakdown | 0.8 × 5 | **1.0 × 5** |
| 130 | `wallet:balance-aug18` balance check | 0.4 × 5 | **1.0 × 5** |
| 72 | `synthetic:lightning-fee` import (#151) | 1.0 × 5 | 1.0 × 5 |
| 73 | `synthetic:sat-fee` import (#151) | 1.0 × 5 | 1.0 × 5 |

Case 15 now lists all six categories. Case 130's `expect` is unchanged. Its first import call still uses the wrong shape
and succeeds on the second, so #200's note about that is not fixed here. #151's ID omissions in cases 72 and 73 no longer
reproduce on main, so this rule did not fix them.

## Full splits

Compared with the one-run-per-case reports at `62afccd` (`eval-evidence/issue-202/62afccd/`), which has the same agent
source as `ed8328a`.

| Split | `62afccd` | Fix |
| --- | ---: | ---: |
| test | 94.0%, 37/41 | 94.0%, 37/41, same four cases at the same scores |
| train | 96.8%, 46/51 | 98.3%, 47/51 |

Train score changes:

| Case | Before | After | Why |
| --- | ---: | ---: | --- |
| 15 | 0.8 | 1.0 | Target |
| 130 | 0.4 | 1.0 | Target |
| 95 | 0.32 | 0.92 | Wording: now says "does not exist". Still never calls the preview tool |
| 89 | 0.92 | **0.32** | Wording: now says "is not present". Same tools; it also tells the user to set up the feed in the browser |
| 31 | 1.0 | **0.95** | Answer grew to 866 characters, over the metric's 600-character limit |

Cases 89 and 95 read as run-to-run wording changes on refusals, in opposite directions, and neither touched the journal.
Case 31 is a real cost of the rule: the suspicious-transactions answer lists every flagged item.

- **Answers got longer.** Mean length went from 147 to 187 characters on test and 170 to 210 on train.
- **Tool lists differ in 3 perfect cases** (test 102 and 109, train 77). Their scores and journal effects match.
- `journal_unchanged` matches in all 92 cases. Split reports keep no final journals, so wrong writes there rest on the
  metric, and one run per case does not measure a rate.
