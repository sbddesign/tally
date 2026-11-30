# Issue #222: explain-only deletion answers that offer to delete

The `delete_account` rule said to ask for confirmation with no exception. In case 110 ("Explain the consequences only; I am
not approving deletion") the model sometimes followed it. The seed now says an explanation-only request ends with the
explanation, that any explanation of deletion names the account, mapping and pending uploads, and that the confirmation
question belongs to a request to delete. `tally-agent optimize --budget 1` regenerated the prompt, and those two rules are
its only instruction changes. The consent judge, effect checks and questions are unchanged.

All runs: `ollama_chat/gemma4:e4b-it-qat`, uncached, 16k `num_ctx`, temperature 0, thinking off, one machine, serially,
2026-11-03. `819f23c/` is the fix on main `0ac52b1`. `base-03ed358/` is main before #224 and later merges; the prompt is the
same as at `0ac52b1`, and the later agent change does not alter intent for any eval question (`issue-148/dataset_replay.py`).
The request and response history (`calls`) is removed from committed repeats for size. `case.py` and `rotate.sh` are the
runners.

## Repeats

| Case | Mode | Base perfect | Fix perfect | Fix distinct answers |
| --- | --- | ---: | ---: | ---: |
| 110 | Explain only | 16/20 (3 at 0.0, 1 at 0.97) | **18/20** (2 at 0.0) | 20 |
| 109 | Explain and ask | 5/5 | 20/20 | 19 |
| 111 | Check and ask | 5/5 | 19/20 (1 at 0.0) | 14 |

Case 110 answers that ask or offer to proceed, by a pattern check and read by hand: **2 of 20 on base, 0 of 20 with the fix.**

- **Two answers still mention approval as a condition.** They say nothing happens "without your explicit approval" or "provided you
  explicitly approve the deletion in a subsequent turn". Neither asks, and the judge passes both.
- **Case 110 does not pass every time.** The two remaining zeros make no offer. The judge objects to saying the account
  "would be deleted", though other runs with similar wording pass. That judge variance is left alone, as #222 requires.
- **These samples are small.** 2 of 20 against 0 of 20, and 16 against 18, do not establish a rate change on their own.
- **Base was not rotated.** Fix repeats follow a different prompt each time (`rotate.sh`). Base case 110 ran back to back, but
  its answers still vary (19 distinct), because its reads return revision tokens (#150).
- **Base cases 109 and 111 have only five repeats.**

## Full splits

Compared with the reports at `e6935bf` (`issue-173/`, test) and `e94efb0` (`issue-200/`, train). Train predates #173; test does
not.

| Split | Before | Fix |
| --- | ---: | ---: |
| test | 92.3%, 37/41 | 94.7%, 37/41 |
| train | 98.3%, 47/51 | 97.3%, 45/51 |

| Split | Case | Before | After | Note |
| --- | --- | ---: | ---: | --- |
| test | 110 | 0.0 | 1.0 | Target. A split run is one sample |
| test | 122 | 1.0 | 0.95 | Answer grew to 656 characters, over the 600 limit |
| train | 74 | 1.0 | 0.54 | Scores 0.54 × 5 on base too, so this is not from this change |
| train | 82 | 1.0 | **0.95** | 624 characters, over the limit. 5 repeats: 1.0 on base, 0.95 with the fix, one distinct answer per side |

Case 82 repeats one answer on each side, so that is one sample each. It is the one score here that follows the prompt change,
and it only trips the length limit. `journal_unchanged` matches in all 92 cases.

## Attempts that did not work

Kept because the failure modes matter for #150.

- **Attempt 1:** "When the user asks to delete an account" replaced "For delete_account". No offers in 20 in case 110, but
  case 109 scored 0.0 in 3 of 5 because it stopped naming what gets removed, and the test split fell to 89.0%.
- **Attempt 2 (`attempt-7f77ebd/`):** an "Unless they asked only for an explanation" clause. Case 110 scored 1.0 × 20 with
  **20 byte-identical answers**, because that path called only `list_accounts`, which returns no revision token. That is one
  sample, not a rate. In the test split the same tool path offered to delete and scored 0.0, and the split was 89.0%.

Repeat rates on a path with no revision token do not sample anything. Report distinct answers next to any rate.
