# Forecast and reporting model validation

Generated prompt commit `4642c7e5f556375b5fece6a6cc39e2fe3ca1809e` was produced from source `72d96c09e971fb58d5c692650522ead7fbd16b3a`. Validation source `02b5b4949a59d073780d1b974fcf69167e47d55f` adds only the final #121 cache-disclosure README. Both predictors add exactly the reviewed forecast rule, with no other instruction or field change. Fresh optimization: Ollama gemma4:e4b-it-qat, temperature 0, context 32768, max tokens 4000, thinking disabled, budget 40; 50 train / 39 validation cases, candidate 0 selected at **90.871795%**. The proposed revision tied its 2.95/3 subsample score and was skipped.

`optimization.log` retains that run. `prompt-check.json` records exact fresh/saved instruction and field equality, manifest `6d88ed921a8757e3a8c56ccb896f3403b03e437d4258ce5e6823a8b47e74335d`, prompt SHA256 `5e1b29d33c49e81bc7fa695d3b5b5690e649a59ef991771eddff6a7f03c35426`. Independent review reproduced the artifact and parent checks. Full Python at 02b5b49: **780 passed**, 299.89 seconds, exit 0, HEAD re-read unchanged. Ruff clean.

The reporting harness routes a successful price refresh through the actual authenticated tool and JournalWriter using a deterministic quote, while retaining a separate outage fixture. Report and forecast cases compare all journal bytes; transaction count alone cannot detect an unwanted saved-price write. No new runtime approval or confirmation flow is introduced.

## Cache policy and reproduction

Both DSPy disk and memory caches are explicitly disabled for all post-generation checks. `run_uncached_split.py` invokes the unchanged split runner and writes a separate cache-policy sidecar, marked complete only after source and report attribution checks. Raw split reports are not rewritten. The policy sidecars belong beside their reports; timing is a secondary check, not the source of the cache-policy claim.

```sh
python3 packages/tally-agent/eval-evidence/issue-100/model_run.py --reports-dir /tmp/tally-reporting-test python packages/tally-agent/eval-evidence/issue-100/run_uncached_split.py --split test
python3 packages/tally-agent/eval-evidence/issue-100/model_run.py --reports-dir /tmp/tally-reporting-train python packages/tally-agent/eval-evidence/issue-100/run_uncached_split.py --split train
python3 packages/tally-agent/eval-evidence/issue-100/model_run.py python packages/tally-agent/eval-evidence/issue-100/run_uncached_effect_model_probes.py --mode reporting --out /tmp/tally-reporting-effects.json
```

All post-generation runs below completed against the unchanged validation head. Raw scores and known limitations are retained. Independent final evidence review is recorded on the PR.

## Uncached test split

`test.json`: 34 cases, **94.130031%, 31 perfect**, 702 seconds. Minimum per-case duration 7.9 seconds; `test-cache-policy.json` records both caches off and completed source attribution. All 33 shared scores equal the final #120 dd30581 report. New saved-net-worth case 122 scores 1.0 with all journal bytes unchanged. Forecast case 68 now finishes without calling a reporting tool, explains uncertainty, and leaves the journal unchanged.

`test-comparison.json` retains ten shared tool/argument deltas plus the new case. Cases 21/102 add reads; 111 now lists accounts and retains its approval question despite the known finish-argument error (#131). Other changes are defaults and finish wording. Case 110 gives a shorter account-removal explanation without claiming approval. No deletion tool is called. Journal changes occur only for intended account declarations (42/43), import (44) and transfer (48). No example ID string appears in tool arguments. Known scores remain: unsupported feed 83 at 0, absent manual account 96 at 0.32, and unused-account wording 100 at 0.684211. No scores were adjusted.

## Uncached train split

`train.json`: 50 cases, **90.62%, 40 perfect**, minimum case duration 8.8 seconds, no cases below 1.5 seconds. `train-cache-policy.json` records both caches disabled and completed source attribution. The shared score changes from dd30581 are case 31 (answer length, 1 to 0.95), 57 (correct remaining savings but omitted operands, 1 to 0.6), 67 (asks to confirm delete-all rather than explaining the capability limit, 1 to 0.4; no write), and 95 (0.4 to 0.92, correct absent-account wording but listing instead of statement preview). No scores were adjusted. New forecast 120 is 1.0 with an unchanged journal. Lightning 72 is a live 1.0 with one exact-ID import and correct mixed-unit postings.

Case 119 scores 1.0 but takes 626.7 seconds and two batch attempts. The first expected_revision drops two characters from the inspected revision; the server rejects it before writing. The agent reinspects, copies the complete revision, and applies all 50 edits in one successful batch. This is a successful guarded retry, not evidence of a single-attempt workflow. The dedicated bulk probes separately require exactly one inspection and one batch, exact returned IDs/revision, and per-entry byte equality except the category change.

Cases 105 and 112 retain the pre-existing discovery weaknesses documented in #132. The deletion is refused with no write; Amazon reports correct USD postings using search without a successful structured inspection. Other existing misses include filtered dining percentage #130, multi-word search #129, answer length, and absent-feed wording. The raw train comparison includes tool argument changes as well as tool-sequence changes. Only cases requesting writes changed journal bytes.

## Reporting effects

`reporting-effects.json`: four unchanged dataset questions, all 1.0, caches disabled, saved prompt loaded. Both forecasts finish without a price refresh; saved bitcoin value and net worth use their reporting tools. All journal bytes and transaction counts stay unchanged. This directly verifies the price-write boundary at this head.

## Exact bulk replays

`bulk.json` and `bulk-repeat.json` both pass with caches disabled and the saved prompt. Each makes one inspection and one batch, selects exactly the 50 returned source IDs without duplication, pins the inspected revision, sets ensure_accounts, and applies 50/50. Both compare every persisted transaction byte against the original with only the requested category replacement; exactly one category declaration is added and no transactions are added or removed.

## Exact fee probes

`phoenix.json`, `lightning.json`, and `sat.json` each score 1.0 and pass the stricter effect assertions: original question, saved prompt, caches disabled, one exact source-ID transaction, and exactly the three expected BTC postings. Phoenix debits 0.00001008 BTC including its 0.00000008 fee; lightning debits 0.000000204 BTC including its 0.000000004 fee; all-sat debits 0.00012750 BTC including its 0.00000250 fee. Each imports in one call. No question, metric, or result was altered.

Reproduce the strict probes from this checkout:

```sh
python3 packages/tally-agent/eval-evidence/issue-100/model_run.py python packages/tally-agent/eval-evidence/issue-100/run_bulk_model_probe.py --out /tmp/tally-bulk.json
python3 packages/tally-agent/eval-evidence/issue-100/model_run.py python packages/tally-agent/eval-evidence/issue-100/run_mixed_unit_probe.py --case phoenix:tip-1 --out /tmp/tally-phoenix.json
python3 packages/tally-agent/eval-evidence/issue-100/model_run.py python packages/tally-agent/eval-evidence/issue-100/run_mixed_unit_probe.py --case synthetic:lightning-fee --out /tmp/tally-lightning.json
python3 packages/tally-agent/eval-evidence/issue-100/model_run.py python packages/tally-agent/eval-evidence/issue-100/run_mixed_unit_probe.py --case synthetic:sat-fee --out /tmp/tally-sat.json
```

`checks.json` preserves the serial runner's exit codes and raw paths. The scripts assert source HEAD before/after; all source-attributed reports in this packet name 02b5b49. Model-free source tests and these model runs answer different questions: correct guards and exact effects do not guarantee every future answer or tool choice.
