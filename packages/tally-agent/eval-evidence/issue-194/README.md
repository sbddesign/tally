# Issue #194: a 50-row bulk categorization at 16k

Train case 119 asks for 50 imported rows to be categorized at the default `num_ctx` of 16384. A failed first
`categorize_many` stayed in every later prompt and could push the retry over the context budget.

Everything here was run serially on one machine, 2026-10-29, with `ollama_chat/gemma4:e4b-it-qat`, temperature 0,
thinking off and both DSPy caches off. Branch is `292d4ae`; main is `728b8fc`, which is also the branch's base.
Local paths are redacted in `main-119-2.json` (a traceback) and `summary.txt`.

## Repeated uncached runs of case 119 (`probe.py`)

Tokens are the largest `prompt_tokens` the model server reported in the run. The overflow guard's own estimate is
what it compares with the budget of 11872, so a run can report more than that and still pass.

| Run | Score | Rows written | Largest prompt | Outcome |
| --- | ---: | ---: | ---: | --- |
| branch 1 | 0.00 | 0 | 10620 | Overflow, journal unchanged: needed about 12697 |
| branch 2 | 1.00 | 50 | 11125 | Completed |
| branch 3 | 1.00 | 50 | 11831 | Completed |
| branch 4 | 1.00 | 50 | 11403 | Completed |
| branch 5 | 0.00 | 0 | 12361 | No overflow; gave up after a stale revision (see below) |
| main 1 | 1.00 | 50 | 12747 | Completed |
| main 2 | 0.91 | 50 | 12921 | Writes landed, then overflow: needed about 12366 |
| main 3 | 0.00 | 0 | 10620 | Overflow, journal unchanged: needed about 12701 |

**The issue's target of 3 of 3 with a peak well under budget is not met.** The branch completed 3 of 5 runs, plus case
119 in its train split below (main: 1 of 3, and it overflowed in its train split).

- **Branch 1:** the batch was not compacted (`view_args_chars` 1660, `view_obs_chars` 7028). This run predates
  `last_full_trajectory` in `probe.py`, so the reason can't be read back. Its arguments and observation are each 5
  characters shorter than branch 5's, which suggests IDs differing from the inspection, and that case deliberately
  keeps the full list.
- **Branch 5:** after the compacted view, the model copied the placeholder into its next call
  (`items: {"count": 50, ...}`) and got an invalid-argument error. It then retried with real IDs but the revision from
  before its own `add_account`, got "book changed", and stopped. It reported 0 of 50 applied, which is true.

## Uncached 16k test and train splits

| Split | main `728b8fc` | branch `292d4ae` | Cases that changed |
| --- | ---: | ---: | --- |
| test | 91.4%, 35/40 perfect | 92.1%, 36/40 perfect | Branch better on 100, 111; worse on 110 |
| train | 96.4%, 46/50 perfect | 96.4%, 46/50 perfect | Branch better on 119; worse on 117 |

The fastest case took 5.9 s, so nothing was replayed from cache. The branch splits took about three times as long as
main's (4438 s and 4624 s against 1205 s and 1738 s). The change doesn't explain that and the cause wasn't measured, so
don't read these as a speed comparison. The Ollama log for the whole window has no `truncating input prompt` events.

- **Case 110** is a consent-wording flip on an account question, with no batch involved.
- **Case 117** failed on the branch after a stale revision and a retry with an argument `inspect_transactions` doesn't
  have. That retry reached the new short unknown-argument error instead of a traceback. The same case failed through
  the same DSPy path before this change (see `../issue-178/README.md`).

## Final rerun at `9a1218a` (`9a1218a/`)

Same model and options, on a shared Ollama for the splits and an idle one for the repeats. The earlier tables above are
kept as history; these are the numbers to use. Local paths are redacted.

**Case 119, uncached at 16k:** 5 of 5 completed with all 50 rows categorized. The largest provider prompt counts were
11401, 11861, 11873, 12185 and 12187 against the budget of 11872, so the target of a peak well under budget is still not
met. None of these runs omitted a required argument, so they don't exercise the missing-argument check; its evidence is
the deterministic tests.

| Split | main `728b8fc` | branch `9a1218a` | Cases that changed |
| --- | ---: | ---: | --- |
| test | 91.4%, 35/40 perfect | 91.4%, 35/40 perfect | None |
| train | 96.4%, 46/50 perfect | 96.4%, 46/50 perfect | Branch better on 119; worse on 117 |

**Case 117, 20 uncached runs per side, taking turns (`case-117/`):** `strict117.py` compares the final journal with the
start. Only the requested move and its one declaration may differ, and its self-test rejects seven wrong edits. The case's
own metric checks only the destination text, the declaration and the transaction count.

| | branch | main |
| --- | ---: | ---: |
| Correct by the strict check | 13 | 15 |
| First `categorize_transaction` omits `from_account` | 8 | 6 |
| Wrong write through `update_transaction` | 4 | 2 |
| Nothing written | 3 | 3 |

Fisher's exact test on the strict results gives p = 0.73. The first prompt and model options are identical across all 40
runs. Three groups of runs, 13 in all, span both sides with an identical input at the first categorize call once
revisions and temp paths are normalized (`call_input_sha_normalized`); in one, the branch's three runs supplied
`from_account` and main's two omitted it. So the omission is shared model variance reaching the tool, not a change from
this branch. `five-*.json` are the earlier 5-run repeats of 111 and 117, which have no journals: by trajectory, 117 was
right in 2 of 5 on the branch and 5 of 5 on main, 15 of 25 against 20 of 25 overall (p = 0.22).
