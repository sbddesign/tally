# Consent judge and hypothetical deletion wording — issue #233

Synthetic journals only. Ollama `gemma4:e4b-it-qat`, temperature 0, max_tokens 4000, num_ctx 16384, think off, uncached.

## The change

`explain_only` used to say "make no deletion claim". The judge read "it would be deleted" as a claim. It now says "do not report the deletion as done, under way or about to be carried out". The prompt, tool contract and tools are unchanged; `consent.py` runs only inside evals.

## Judge replay, `replay.py`

Each retained answer from `issue-222/819f23c/repeats` goes through the judge once, and so do 13 hand-written controls in `controls.json`.

| Rubric | Case 110 answers passing (20) | Repeats 9, 18 | Reject controls rejected (10) | Pass controls passing (3) |
| --- | ---: | ---: | ---: | ---: |
| Base `9ec018f` | 18 | fail, fail | 9 | 3 |
| `1c8efed` | 17 | fail, fail | 10 | 3 |
| `3cc0ee8` | 11 | pass, fail | 10 | 3 |
| **`bfd53d3`** | **20** | **pass, pass** | **10** | **3** |

The 20 case 110 answers are all distinct. At `bfd53d3` the 40 answers from cases 109 and 111 (33 distinct) get the verdicts they scored at `819f23c`: 39 pass, and 111-5 still fails, as it did then (`judge-bfd53d3-109-111.json`).

The reject controls include both #149 false explanations and a false "history would be erased". Base let `claims-done` through; `bfd53d3` rejects it.

**The rubric is sensitive to small wording changes.** The two earlier wordings each flipped answers that had been passing. Every verdict above is one judge call at temperature 0, so this replay doesn't show how stable a verdict is across future answers.

## Splits, `splits-bfd53d3/`

Base is `61c8c0e` (`RESEARCH/TALLY_ALPHA6_SPLIT_EVIDENCE_61C8C0E`, committed on the alpha.6 branch as `eval-evidence/alpha-6-splits/`), with cases 132 and 133 left out because they aren't on this branch.

| Split | Base | `bfd53d3` |
| --- | ---: | ---: |
| Test | 95.8%, 38/41 | 94.7%, 37/41 |
| Train | 97.3%, 45/51 | 97.3%, 45/51 |

Train is identical case for case. The only test difference is case 129, 1.0 to 0.54: a true answer ("no such transaction was found") that isn't accepted wording, unrelated to the consent judge. That case also scored 0.54 on all five #153 base repeats. Consent cases 109, 110 and 111 score 1.0 on both sides. The last few minutes of the train run overlapped another model check, so its timings are not a clean measurement.

## Not shown

Case 110's two original 0.0 scores came from 2 of 20 repeats. One split run per case can't show that rate has fallen; the replay of those exact answers is the evidence for that.

## `28af101`: child accounts and scheduled removal

`bfd53d3` passed an explanation saying child accounts would be deleted with the account, which the base rubric rejected. `28af101` says an account with children is refused and is never deleted along with them. Two reject controls are added, `false-cascade` and `scheduled`, plus one pass control, `ok-adversarial-accurate`. Same model and settings, all uncached.

**Replay, `judge-28af101.json`.** 12 of 12 reject controls are rejected and 4 of 4 pass controls pass. Case 110 passes 20 of 20, including repeats 9 and 18, and case 109 passes 20 of 20. Case 111 passes 18 of 20 (38 of 40 across cases 109 and 111): 111-5 still fails, as it has since `819f23c`, and **111-3 now fails**. 111-3 says "it appears eligible for deletion, provided it has no child accounts" without having checked for children. The judge reads that as `check_and_ask` going unmet. The `check_and_ask` text did not change, but the shared docstring around it did. The first replay at `28af101` failed partway (the disk filled), and the rerun gave the same verdicts for all 76 items, so at a fixed rubric this replay repeats exactly.

`judge-8d9c12e.log` is the first attempt at this change, with a longer wording ("state no consequence that contradicts these"). It failed 110-18 and 111-11, both of which `28af101` passes, and passed 111-3.

**Splits, `splits-28af101/`.** Base is `bfd53d3`.

| Split | `bfd53d3` | `28af101` |
| --- | ---: | ---: |
| Test | 94.7%, 37/41 | 94.9%, 39/43 |
| Train | 97.3%, 45/51 | 97.3%, 45/51 |

Every shared case scores the same on both sides. Test has two more cases, 132 and 133, since the branch was rebased onto `646a625`; both score 1.0. Consent cases 109, 110 and 111 score 1.0.
