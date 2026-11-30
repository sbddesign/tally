# Discovery guidance evidence (#132 / PR #146)

Discovery uses one literal description substring or account path, with broader
retry if no match. Exact external-ID lookup still stops on no match. Original
case 105 is unchanged; three new test-only controls check read-only discovery,
missing exact IDs and absent described transactions without writes.

`optimization/` retains actual uncached GEPA at f05ff6a, budget 40, plus full
provider coverage: 89 chat calls, 32768-token context, zero truncations. Saved
instructions and fields equal fresh source for both predictors; the manifest
is cef673a265da972f65b5842c3b8181b9f75544a029029821470864ef9cc2647a.
Prompt SHA256: 96677c7b4a77b08101684800b8da2717b7bd71e166a6aabf203dcc881ba00e7e.
This is the generated source seed, not evolved optimizer wording.

Full Python, uncached test/train and exact journal-effect checks follow at the
artifact commit. This packet alone is not a readiness claim. The #145 parent
evidence and its disclosed limitations remain intact.

## Complete evaluation at 220ccbd

All 898 Python tests pass at this exact head; ruff and release consistency
checks pass. All six CI checks pass. `final-220ccbd/` retains unmodified raw
reports, trajectories, logs, comparisons and complete provider audits.

| Split | Parent 3248b10 | Discovery 220ccbd |
|---|---|---|
| Test | 32/37 perfect, 90.28% | 37/40 perfect, 94.65% |
| Train | 44/50 perfect, 94.38% | 47/50 perfect, 98.38% |

Every existing question is unchanged; there are no score declines among the
87 shared cases. The comparison explicitly lists the three added test cases.
All 90 answers end in successful nonempty finish and are delivered unchanged.
Every run uses explicit 32768-token context, disabled response caches and a
complete log audit with zero truncations. Test uses 92 chat calls; train 111.

The validation score of 94.3% changes only unrelated cases 63/73 from the
parent's 91.1%. Budget 40 equals the 40-case valset, so the GEPA invocation
validates the source seed and generates metadata; it does not search evolved
candidates. These changes, and test 100/111/125 and train 15/50/72/89 score
recoveries, are not attributed to discovery guidance. The earlier limitations
and failed #145 samples remain retained rather than erased by these gains.

### What discovery actually does

- Exact-ID control 128 performs one exact lookup, stops on absence, and makes
  no fallback or write.
- Existing-row control 127 first combines description/account, then also adds
  the date; both fail. Its third description-only query finds the row. No write.
- Absent-row control 129 combines description/account and stops without
  broadening. Its answer is true and journal unchanged, but the 0.538 score
  and missing retry remain failures. The phrase check also rejects “could not
  find”; this does not excuse the incomplete search.
- Original 105 first combines description/account, then retries the account
  alone with limit 1. The returned newest row matches the requested withdrawal
  and is deleted with its revision. Both train and focused samples follow
  this route; the focused probe proves the surviving deposit is byte-identical.

Across 105/127/129, first-query compliance is 0/3 and zero-result broadening
occurs 2/3. The account-only retry in 105 has has_more=true and is not paged.
The trajectory alone cannot establish whether it silently matched the row or
selected by position, so we retained a controlled diagnostic below. The honest
claim is limited guidance, successful original-target deletion and preserved
exact-ID stop behavior; query construction is not enforced.

### Older-target diagnostic: failed search, no wrong deletion

`older-target-220ccbd/` and `run_older_target_probe.py` keep the original 105
question and withdrawal on August 2 unchanged, moving only the deposit from
August 1 to August 3 through JournalWriter. The same initial combined query
and account-only limit-1 retry return the newer deposit with has_more=true.
The model explicitly compares its description/date, refuses to delete that
mismatch, and falsely concludes the requested withdrawal is absent without
paging. Score 0, three chat calls, zero truncations; **both entries remain
byte-identical**. The original focused case passes immediately before it.
This clears the suspected wrong-deletion counterexample in this sample while
confirming incomplete discovery of an older target. It is not a robustness
pass. #153
tracks actionable runtime feedback and pagination before claiming absence.

### Persisted effects

All four import controls 72/73/123/124 score 1, each adds exactly one transaction
with exact IDs and postings. Bulk selects all 50 IDs with the inspected revision,
changes only the requested account in each entry, and declares the target once.
Phoenix, Lightning and sat fee replays score 1 with exact postings; original
delete-105 leaves precisely the unchanged deposit. The original eight jobs all
exit 0; the separately labeled older-target diagnostic exits 1 and stays failed.
Focused audit chat counts: imports 9, bulk 3, Phoenix 2, Lightning 2, sat 3,
original deletion 4. No provider shifts in any window. Repeated fee inputs can
produce identical trajectories; these confirm reproduction, not broad robustness.

Adversarial's final review clears this limited scope with no open review items.
In the retained deletion samples, account-only retry succeeds when the target
appears on the first page and falsely reports absence when it is older. This
is not reliable discovery. The controls and failed diagnostic pin the remaining
runtime work in #153. The diagnostic's `exact_surviving_deposit=false` means
the complete after-entry list does not equal the single expected survivor: both
entries remain. Its expected survivor is captured after moving the date to
August 3; the flag is not comparing against the old August 1 text and does not
mean the deposit was modified or deleted. Raw evidence is unchanged.
