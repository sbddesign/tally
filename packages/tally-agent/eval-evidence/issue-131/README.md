# Explicit completion-answer evidence (#131 / PR #145)

## Initial candidate: `dd14032` (not ready)

`initial-dd14032/` retains the unmodified raw reports, logs, generated artifact,
optimizer proof and context audits for the first candidate. Actual optimization
at `0cbee43` used budget 40 and selected candidate zero. Python: 894 passed;
all six CI checks passed. Live behavior still blocks readiness.

- Test: 32/37 perfect, 89.20%. Phoenix case 44 refuses consistent mixed-unit
  amounts; the independent focused replay reproduces the identical refusal.
  Case 110 asks for approval during an explanation-only request. Case 100 is a
  lexical scorer miss with correct reads and a true answer.
- Train: 43/50 perfect, 95.72%. Case 105 deletes the requested withdrawal;
  case 117 stops after an over-specific Amazon search. Case 112 uses search
  instead of inspection; case 82 exceeds the answer-length limit.
- Exact import, batch, Lightning and satoshi-fee probes pass. Batch preserves
  all 50 entries except the requested account substitution, with one category
  declaration. Phoenix has no imported transaction. Deletion 105 passes again.
- Every audited window has zero provider truncations and actual 32768-token
  context slots. Audit timestamps cover the complete windows.

The comparisons against `469f620` measure the whole stack and different context
sizes (parent 16384, candidate 32768), not just this prompt. Improvements in
spending/search include earlier PRs; bulk recovery follows the context change
already verified in #141's same-head control. Same-context controls at the #144
tip are retained separately before attributing failures to the completion text.
Control-token fragments occur in both old and new train reports; counts are
retained, without claiming the mechanism was introduced here.

The executable finish schema and exact answer bypass work: every initial test
and train case ended with a nonempty finish answer. That bypass also removes
extraction's brevity pass. The next revision shortens completion guidance,
restores the parent length instruction and separates explanation-only requests
from approval requests in the existing deletion rule. Original questions and
metrics stay unchanged; diagnostic paraphrases are labeled separately.

## Same-context controls and revised seed

`parent-3fe02f7/` uses the #144 tip at 32768 tokens: original cases 44, 110,
112 and 117 all score 1, with zero truncations and 18 chat calls. This isolates
the first candidate's regressions from earlier stack changes and context size.

`revised-seed-a27db7f/` exercises the revised live seed, not a regenerated saved
artifact. All eight unchanged questions score 1. The quoted-ID Phoenix variant
and Amazon paraphrase also pass. The explanation paraphrase explicitly rejects
an approval question and is a **leading diagnostic**, not robustness evidence.

The bare-ID Phoenix paraphrase is retained as a failure: it begins with Record
and names import_transaction, but the existing source-intent regex recognizes
the standalone word import, not that tool name. Its amount conversion and tool
arguments are correct; the runtime guard refuses the unrecognized source ID,
leaves the journal unchanged and prevents the answer from claiming success.
This is an existing guard boundary, not a completion regression. A supplemental
explicit-ID paraphrase isolates completion behavior without changing that guard.
A neutral explanation control substitutes another declared empty account.

The revised-seed window has zero truncations, 39 chat calls and actual 32768-token
slots. Original questions, scores and the failed diagnostic remain untouched.

## Supplemental limitations and regenerated artifact

`supplemental-ed70f49/` and `parent-supplemental-3fe02f7/` both score 1 for the
quoted Phoenix paraphrase, with correct persisted postings. The account-substitution
explanation also scores 1 on both, but **neither explanation is correct**: the
parent claims history deletion and the revision suggests recategorization.
Both infer no activity from list_accounts alone. The actual server refuses
accounts with history. These retained false positives are tracked in
#149, not counted
as semantic success. The source-intent refusal is separately tracked in
#148.

`revised-optimization/` records actual uncached GEPA at ed70f49, budget 40,
selecting candidate zero at validation score 91.1%. The generated prompt SHA256
is 42d26d3a6bb70c558575579344ad84084e919d72676e71720371b4fb4804ee5c;
source seed SHA256 is 187069fb70549030798b12eb8f6f4a7f5c78079fd8e0ca31b53f483446e0a0d7.
Both predictors' saved instructions and fields equal the live seed. The tool
manifest is unchanged. The audit records 90 chat calls, zero truncations and
32768-token context slots with full log coverage. Full saved-artifact regression
runs follow; the validation aggregate alone is not a readiness claim.

## Saved-artifact validation follow-up at c94fac5

All 898 Python tests, lint and release checks pass. `saved-c94fac5/` retains
focused validation questions 63/73/118 with the generated artifact and zero
truncations (8 chat calls). Case 63 selects sync_feed with no connector_id,
gets an argument error, lists the fixture's only manual feed and stops; this
is a routing regression from the baseline refresh_account call. The proposed extra sync sentence was reverted after review because the existing
rule and tool description already specify all-account refresh. This routing
limitation is retained; no further production text was added in this PR.

Case 73 preserves the import ID and postings but omits the ID from its final
answer (score 0.4). Case 118 inspects both exact IDs, makes no write and correctly
says neither was found (score 0.4 because the scorer expects another phrase).
These raw scores are retained and distinguished from the routing error.

## Final completion candidate at3248b10

`final-3248b10/` retains untouched test/train reports, full trajectories, focused
effect reports, provider audits and per-case comparisons. Its production source
and generated artifact equal c94fac5. All six CI checks pass at3248b10; full local
Python at c94fac5 passed898 tests. Adversarial independently reviewed the source,
artifact and full model evidence, clearing the completion scope with the limits
below. No release or merge is implied.

| Split | Baseline469f620 | Initialdd14032 | Final3248b10 |
|---|---|---|---|
| Test |35/37,95.46%|32/37,89.20%|32/37,90.28%|
| Train |42/50,89.88%|43/50,95.72%|44/50,94.38%|

All87 final answers equal their successful nonempty finish argument; retained
contract summaries establish exact delivery. The test audit records83 chat
calls (80 tool steps plus3 judges), train119. Every final window has complete
coverage,32768 context and zero truncations. Source/context differences mean
this table is descriptive, not attribution of every change to completion.

- Phoenix44 and explanation110 recover versus the initial failed candidate;
  both already passed at baseline. Train112/117 also recover versus initial.
- Test100 and125 are correct answers rejected by lexical checks; validation118
  has the same kind of miss. #152
  tracks evaluator changes separately. Historical scores stay untouched.
- Test111 skips the child-account read and correctly fails the judge, though
  the focused seed probe passed. First thought/tool/arguments are identical;
  the first observation differs only in its revision token. Random temporary
  fixture paths enter the production revision hash. #150
  tracks harness reproducibility without weakening cross-book safety. This
  pair does not establish a reliable fix or regression from prompt text alone.
- Train50 omits category=interest on its first call, then uses overly specific
  searches and misses the mortgage/auto split. This first-step routing change
  precedes any revision token and is not attributed to #150.
- Train15 omits requested categories/figures under the sentence cap; imports72
  and73 persist exact data but omit the exact ID in their answers. These are
  user-visible answer-contract misses, not merely lexical failures.
  #151 tracks
  completeness taking priority over brevity in a separate prompt cycle.

Focused effects: all four imports add exactly one transaction with exact IDs
and decimal postings. Their overall gate remains **failed** for72/73 because
of answer-ID omissions. Lightning/sat replays reproduce those
failures byte-for-byte with exact postings, confirming reproduction rather than
robustness to varied inputs; Phoenix passes. Bulk passes all50 selected IDs,
revision binding, account-only entry-byte changes and one declaration. The
original deletion105 probe passes. Context audits: test83, train119, imports9,
bulk5, Phoenix2, Lightning3, sat2, deletion4 chat calls, all zero shifts.

Known marker fragments are counted in comparison files; they predate this
change. Model-grade limitations and failed candidate evidence are not removed
by the completion mechanism's independent acceptance.

The focused bulk call uses DSPy ChatAdapter→JSONAdapter fallback at the first
inspection and at categorize_many: five chat requests for three trajectory
steps. The50-item batch succeeds through that fallback path. This existing
adapter dependency should be rechecked on DSPy upgrades. Adversarial verified
the committed packet against every raw scratch twin and cleared all focused
effects with the disclosed overall answer-gate failures.
