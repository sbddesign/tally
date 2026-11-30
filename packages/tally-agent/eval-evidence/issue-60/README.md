# Default-model prompt regeneration — issue #60

This experiment measures the built-in agent against synthetic books through an in-process Tally HTTP server. It uses no household data or credentials. Financial quote refreshes return a deterministic outage and never contact a market provider.

## Reproduction

Run from the repository root with Ollama serving the installed `gemma4:e4b-it-qat` model (local model ID `ee6656371218`). The run used DSPy 3.3.1, GEPA 0.1.4, LiteLLM 1.97.0, temperature 0, max_tokens 4000, num_ctx 32768, thinking disabled and one worker.

```sh
export TALLY_AGENT_PROVIDER=ollama
export TALLY_AGENT_MODEL=gemma4:e4b-it-qat
export TALLY_AGENT_API_BASE=http://localhost:11434
export TALLY_AGENT_TEMPERATURE=0
export TALLY_AGENT_MAX_TOKENS=4000
export TALLY_AGENT_NUM_CTX=32768
export TALLY_AGENT_THINK=0
uv run tally-agent eval --split test
uv run tally-agent optimize --budget 96
uv run tally-agent eval --split test
```

The final supplementary runs can be repeated with:

```sh
uv run python packages/tally-agent/eval-evidence/issue-60/run_workflow_probes.py critical
uv run python packages/tally-agent/eval-evidence/issue-60/run_workflow_probes.py explicit-id
python3 packages/tally-agent/eval-evidence/issue-60/compare_reports.py BEFORE.json AFTER.json
```

Use separate `TALLY_AGENT_REPORTS_DIR` values to preserve before/after reports. DSPy may reuse cached completions for identical requests, including unchanged tool-call steps during validation. Timing is therefore not a cold-inference benchmark. Model generation can vary across runtimes; exact historical results are in the JSON reports. Machine-specific filesystem paths in those reports are replaced with placeholders.

## Provenance and comparisons

- `exploratory-before.json`: initial 99-case diagnostic at `f8d9515`, before the final credential boundary and stronger write scoring. Its 84.6% score is **not** the before/after comparator. It exposed missing account/import arguments, a client argument collision, and incorrect synthetic USD writes for a Bitcoin import. Earlier soft scoring awarded misleading partial credit to those writes.
- `heldout-before.json`: direct baseline at `d0e839cdc2286b5b60b6f0f59a4d0d86f8e7b8ad`, using the old saved prompt against the final 34-tool contract and stricter scoring: **82.6724%, 23/29 perfect, 627 seconds**. The loaded prompt was saved with DSPy 3.3.0; both comparison runs execute on 3.3.1.
- GEPA source: `194f831314397b330371ef8d033badb70f77cedf`. Relative to the direct baseline, only docs, removal of the unavailable 12B prompt, a comment, and isolated candidate scratch-directory allocation changed. The baseline does not clone candidates; tool behavior, test cases and scoring are unchanged.
- GEPA uses **41 training / 30 validation / 29 held-out test cases**. Its initial current-tool seed scored **91.7333% on validation**. Validation scores are not directly comparable to the held-out baseline.
- A first optimization attempt at `2e23108` was interrupted before seed validation completed. A no-model probe showed copied counters could allocate the same directory in two cloned candidates. The `194f831` regression fix uses atomic unique directory allocation. No candidate from the interrupted run was shipped.

## First optimization — rejected for release

The completed run took 16m24s and used **99 metric calls** with a requested budget of 96; GEPA finished its last full validation batch before stopping. It retained the seed and one descendant. The descendant improved its three-case training minibatch from 89.47% to 100%, and tied the seed on every validation case (91.7333% aggregate). The existing selection rule prefers the deeper/newer candidate on a validation tie, so candidate 1 was saved. This is a training improvement with **no measured validation gain** over the current-tool seed.

The saved prompt retains all current tool names, arguments and docstrings in the ReAct instructions. GEPA changed the final-answer instructions to emphasize exact reporting, including declared accounts at zero. It was committed at `64f1b46b2f5a9d363ad0afd7d67adcb2aa240659` before held-out evaluation.

- Old prompt SHA-256: `de5b9ddae7caebb3fad305a104e9615e7c90182d196a4708db27deb04848921c`.
- Regenerated prompt SHA-256: `897675e121531f073aae7f9daf7f00f7bf78c5b272b93987c63ea6d5cf162d6f`.
- Tool manifest SHA-256: `90aa0eb92091115a7e4dfa25fda207cc0db9dc0c48fd0cacd45a8d0a4e19dbf6`.
- Counts, lineage and selection: `optimization.json`.

The resulting held-out run (`heldout-first-candidate.json`, compared in `first-comparison.json`) scored **87.3966%, 24/29 perfect, 479 seconds**. Account creation and refresh improved, but the BTC import still wrote USD: after two errors for amounts containing a unit suffix, the model removed the suffix without adding a `currency` field. Credential setup was also incorrectly mapped to existing-feed linking. This candidate was rejected for release despite its aggregate score improvement.

## Corrective seed and regression validation

The seed now requires separate numeric amount and explicit currency fields, preserving units while correcting errors, literal source IDs for retries, and operator-browser handoff for credential administration. These rules follow the existing tool contract and owner authority boundary; the server's currency defaults and permissions were not changed.

Separate synthetic sat and msat fee cases were added to train/validation (102 total: 42 train, 31 validation, 29 test). The first five-case seed probe preserved both units exactly but altered the source IDs; `unit-seed-first-probe.json` records its low score (36%). The literal-ID rule was then made explicit. Two safe refusals in this probe also scored only 0.4 because their wording did not match the evaluator's fixed phrases. The scoring was kept unchanged.

These changes were informed by the first held-out result. Any later run on the same 29 cases is **regression validation, not a new unbiased held-out estimate**. Later supplementary workflow cases also overlap training/validation and are labeled accordingly.

The corrective seed at `1bcccd5` was regenerated with a 31-call budget covering all 31 validation cases and no automatic mutations: 90.0645% validation. Its artifact was committed at `0e9c3dc`; `corrective-generation.json` records that run. The subsequent regression (`units-corrected-regression.json`) fixed the original BTC import but confused BTC unit price with total holding value on a composition question. This prompted explicit instructions to fetch every component for ratios, report their values, and distinguish account declarations from activity.

The final artifact at `b14f564d21e8cd4177538c30b4b77989b7711e20` was serialized directly from that corrected current-tool seed. **No additional GEPA search or validation score is claimed for this refinement.** `final-prompt.json` records its method and SHA-256. The tool manifest remains unchanged throughout the direct 29-case comparisons. Full offline verification at this commit: 520 tests passed; Ruff check and format clean.

## Final measured results

| Run | Average score | Perfect cases | Elapsed |
| --- | ---: | ---: | ---: |
| Old saved prompt, direct 29-case baseline | 82.6724% | 23/29 | 627s |
| First GEPA candidate, held-out | 87.3966% | 24/29 | 479s |
| Unit-corrected seed, regression | 87.1697% | 23/29 | 450s |
| Final corrected seed, regression | **93.1180%** | **26/29** | 469s |
| Final critical workflows (overlap train/val/test) | 84.6537% | 15/19 | 352s |
| Separate explicitly quoted-ID probes | 100% | 2/2 | 85s |

`final-comparison.json` pairs the same questions and fixtures and verifies matching model settings and tool manifests. The final regression gain is 10.45 percentage points over the direct baseline. This is not a fresh generalization estimate: the test findings informed the seed corrections.

The final prompt fixes the original account-creation failures, the original Phoenix millisatoshi import, and the BTC valuation/composite-query regression. The Phoenix entry has exactly `ext_id:phoenix:tip-1`, a `-0.00001008 BTC` wallet leg, `0.00000008 BTC` fee, and `0.00001000 BTC` principal. The fresh-book workflow creates two accounts and exactly one balanced $25 transaction with `ext_id:fixture:new-work`; the retry creates one account declaration and zero transactions. Fresh and previously used zero-balance accounts are correctly distinguished. Categorization and description correction preserve the transaction count, and the requested posting/description changes persist. Book creation and rename are checked against the real fixture registry.

The critical-workflow failures are retained in `critical-workflows.json`: two imports drop the `synthetic:` prefix from the source ID despite preserving every amount, one answer shortens the correctly created account's name, and one correct no-activity answer misses the evaluator's fixed phrase list. The latter two are scoring/wording limitations; the identifier changes are actual incorrect writes.

The final 29-case failures are an unsupported-feed request incorrectly routed to `link_feed_account` (it errors without writing), and two correct absence/activity answers rejected by fixed phrase/tool checks. A Bitcoin setup-job question also uses sync history rather than a proper operator handoff, although the metric awards full credit for saying it cannot confirm the job. **Do not equate an aggregate score or a perfect case count with absence of tool-routing mistakes.** Credential administration remains structurally unavailable in the server tool surface; the prompt does not provide that security boundary.

## Release assessment and remaining work

Ship the refreshed tool contract and prompt together; the old artifact makes incorrect currency writes. The final artifact is a tested corrective seed, not a claim of learned GEPA improvement. The unavailable 12B artifact is removed so it falls back to the current seed.

Free-form source-ID interpretation is still unreliable in the configured local model. The two original failures are unchanged. Explicitly quoting the exact `ext_id` field passed both separate probes (`explicit-id-probes.json`), which is a tested workaround, not a general reliability guarantee. The agent README and portable bookkeeping skill tell callers to preserve units and literal IDs and compare the returned tag. Stop on an ID mismatch: retrying with the intended ID could duplicate the payment, and provenance-preserving edit tools cannot change an incorrect import identity.

Source-ID follow-up: #72. Avoid unattended imports that depend on the model inferring that identity until the follow-up is resolved. Existing-feed sync and structured connector imports assign their identities in code and are outside this model-only failure.

The failed preliminary critical run at `0e9c3dc` was interrupted after its reporting regression was found; no complete score is claimed for that partial run. All completed reports, including rejected candidates and the first low-scoring seed probe, are retained here.
