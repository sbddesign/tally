# Discovery feedback — issue #153

Synthetic journals only. Ollama `gemma4:e4b-it-qat`, temperature 0, max_tokens 4000, num_ctx 16384, think off,
uncached (`case.py`, `paging.py`, `splits.sh`). Each repeat rotates a fresh fixture path, so it follows a different prompt.

## Heads

| Label | What it is |
| --- | --- |
| `base-61c8c0e` | `56aad51` plus the two eval-case commits. Prompt and tool description as on main. |
| `fix-d5ded3e` | Response field, plus a tool description sentence naming it and combined queries. Regenerated. |
| `fix-618072a` | Response field, plus a shorter sentence naming it only. Regenerated. |
| `fix-aab39b8` | Response field only. Prompt and tool description as on main. |
| `fix-240a793` | The same, with a grammar fix to the `more_matches` message. |
| `fix-6072b68` | The same, merged with main `617e189`. Splits ran here. |

## Commits after the splits

`6072b68` is the last head the model ran on directly. Since then:

- `bcd7ec3` changes the advice for some account names. `6072b68` sorted the known paths longest-first; a later commit sorted them alphabetically and wrongly called that equivalent, so `assets:bank savings 2026-08-01` named `assets:bank` and the text `savings`. `bcd7ec3` restores longest-first. It also treats a known path joined to a word by a dot or slash as part of that token, so a missing `assets:bank.unknown` gets no advice. Rows and journals are unaffected.
- A redundant condition was removed, tests were added, and main was merged. Those main merges did not touch the agent or core packages.

**Replay against `bcd7ec3`:** `replay_feedback.py` sends every retained first-page query through the current code on a fresh copy of its case's fixture, and compares the `combined_query` advice with what the model saw. Across the `6072b68` splits, the repeats and the paging runs, 202 calls compared, 77 of them with advice, and none differ (`regen-bcd7ec3/replay_feedback.txt`). One call was skipped because earlier writes in that run had changed the book, and one had no JSON observation. The only retained query with a dot or slash is `fixture:bulk/`. So the runs above carry forward to this code: the eval books have no account the fix changes.

## Regeneration, `regen-bcd7ec3/`

`tally-agent optimize --budget 1` on `bcd7ec3`, candidate 0, the same budget as the two sentence trials. The prompt file came out byte-identical to main (sha256 `40c83aa4…`), so the prompt needs no commit and no new comparison.

Budget 1 evaluates the seed on the 40 validation cases (0.9235 here) and proposes no new instructions. It checks that the prompt built from the current tool manifest and seed is what ships. It does not show that no better prompt exists. It also ran with the optimizer's default cache settings, so 0.9235 is not an uncached score.

## Repeats, `repeats/`, `paging/`

`table.py` and `absence.py` print these from the raw JSON.

| Check | Base | `d5ded3e` | `618072a` | Field only |
| --- | ---: | ---: | ---: | ---: |
| Cases 105, 127, 132: first query is combined | 0/15 | 15/15 | 15/15 | 0/15 |
| Case 129: another query after zero rows | 0/5 | 5/5 | 5/5 | 5/5 |
| Case 133: says an existing row is missing | 5/5 | 0/5 | 0/5 | 2/20 |
| Forced one-row pages: next page read, correct answer | 5/5 | 5/5 | not run | 5/5 |
| Case 128: exact ID stops with no fallback | 5/5 | 5/5 | 5/5 | 5/5 |
| Cases 105, 132: delete the right row, exact survivor | 10/10 | 10/10 | 10/10 | 10/10 |

Field only combines `aab39b8` (5 repeats per case) and `240a793` (15 more of case 133, and the 5 forced pages). In the
sentence runs case 133's second query was usually the description, which finds the row on one page, so 0/5 there does not
show that the sentence fixes paging. They reached the paging path in only one run in ten.

The field-only false answers:

- `repeats/fix-aab39b8/133-5.json`: read one page, saw `has_more` and the feedback, said the row does not exist.
- `repeats/fix-240a793/133-8.json`: asked for page 2 without `expected_revision`, got the error, stopped, said no match.

`repeats/fix-240a793/133-7.json` stopped after page 1 and said the row "does not appear in the first row of results":
incomplete, not false, scored 1.0.

**Scores cannot show this bug.** A false absence loses only the reject weight, so it scores 0.92. Count the answers
instead. Base's five false answers in case 133 recorded 1.0 because they predate the reject list; under it they would
score 0.92. That figure comes from the metric's weights and live run `133-5`, not from a rescore of those five files.

## Splits, `base-61c8c0e/`, `fix-6072b68/`

| Split | Base | Fix |
| --- | ---: | ---: |
| Test | 96.0%, 40/43 | 94.8%, 38/43 |
| Train | 97.3%, 45/51 | 97.3%, 45/51 |

No journal effect or count differs in either split. Train scores are identical case for case. Two test cases differ:

- **Case 129, 1.0 to 0.54.** The answer is true: "No such transaction was found". That phrase is not in the accepted
  wording. Base scored 0.54 on all five repeats too, so its 1.0 in the base split was the lucky run.
- **Case 110, 1.0 to 0.97.** A long answer (657 characters) after an extra `list_accounts` call. The case runs no
  combined query and no `has_more` page, so the field is not in its path, and the prompt is unchanged.

## Cost

Zero-row combined queries now take one more model call to answer where they used to stop, and that is the point of the
change. Cases 129 and 133 start combined on both sides.

## Not shown

`more_matches` has no measured benefit on the forced-page probe: base already reads the next page 5/5. #153's original
older-target failure came from `220ccbd`. Its benefit, if any, cannot be separated here from the `combined_query` retry
that leads to case 133's paging path.

`discovery_feedback` is advice: the model can and does ignore it. No Nix, browser or live feed ran for this.

The repeat and paging JSON here omit the provider `calls` (full prompts), which cuts them from 21 MB to about 1 MB.
