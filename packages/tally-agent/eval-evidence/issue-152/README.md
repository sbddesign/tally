# Issue #152: correct answers scored down by phrase matching

Three correct no-write answers lost marks because a phrase list did not cover their wording. This changes only what the
evaluator accepts. Questions, tool requirements, effect checks and the prompt are unchanged, and no model ran for this issue.

| Case | Retained answer | Change |
| --- | --- | --- |
| 100 | "no recorded transactions" | Added to the accepted list |
| 118 | "Neither … was found" | "neither" counts only as a whole answer saying the IDs are not in the ledger; "both were found", "both exist" and "both are present" rejected |
| 125 | "never changes transactions or balances" | `expect=["no"]` becomes an opening "No", "does not repair missing transactions or change your balances", "no effect on your transactions or balances", or "never changes transactions or balances" as a whole answer; "yes", "it repairs …" and similar rejected |

Case 125's old `"no"` matched anywhere after spaces were removed, so "know" or "note" passed and "never" did not. A
`Regex` is needed because `_norm` strips commas and spaces, which leaves "no" unable to mean a whole word. It is a `str`
subclass because case 118 is in the val split: cases stay JSON-friendly on the optimizer path, and no optimizer run was needed.

## Rescoring

`rescore.py` rescores every retained answer for these three questions and writes `rescoring.json`. Retained reports keep their raw
scores. Both columns use the current metric, with the expectations from before and after this change, so later metric
changes are not counted here. Old reports reuse IDs for other questions, so matches are by question text.

| Case | Before | After | Answers |
| --- | ---: | ---: | ---: |
| 100 | 0.68 | 1.0 | 17 |
| 100 | 1.0 | 1.0 | 15 |
| 118 | 0.4 | 1.0 | 1 |
| 125 | 0.4 | 1.0 | 1 |
| 125 | 1.0 | 1.0 | 15 |
| 125 | 0.0 | 0.0 | 1 |

No score goes down. The case 125 answer at 0.0 is `issue-113/initial-test.json`, where the model called
`review_sync_warnings`, a write; the effect check still fails it.

## Limits

- **Scores will read higher.** Comparing a split from before this change with one after it overstates improvement: case 100 alone
  moves the test split by about 0.8 points when it answers this way. Rescore the old report first.
- **Phrase lists stay phrase lists.** `test_eval_wording.py` pins these answers and contradictory ones. The "neither" and "never" forms
  allow no free text, so a correct answer worded any other way stays low, such as "Neither ID exists" or "Reviewing neither repairs
  missing transactions nor changes balances" (1.0 before this change, 0.4 now). A correct answer scored too low is the intended side of this.
- **Case 125 can still pass a false answer it passed before.** "No, it only restores missing transactions and recalculates your balances"
  scores 1.0, and so does a false claim added after "does not repair missing transactions or change your balances". Both contain "no", so
  both already scored 1.0 with the old `expect=["no"]`.
- **A reject only costs 0.1,** so an answer that says both the right and the wrong thing scores 0.9, not 0.
- **The similar `expect=["no"]` on the Strike deposits question is unchanged.** #152 does not list it, and no retained answer shows a
  defect there.
