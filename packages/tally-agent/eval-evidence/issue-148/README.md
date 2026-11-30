# Issue #148: explicit import requests refused before HTTP

`_IMPORT_INTENT` missed "using import_transaction", "ext id", and a source ID between "payment" or "transaction" and "from
my statement". The runtime then refused the request for lacking a source ID. These phrases now count as import intent. The
rules for ambiguous, conflicting and punctuated IDs, and for IDs in history, are unchanged.

All runs: `ollama_chat/gemma4:e4b-it-qat`, uncached, 16k `num_ctx`, temperature 0, thinking off, one machine, serially,
2026-11-03, at `de9ebbb` on main `03ed358`. No prompt changes. `probes.py` is the runner.

## Three uncached repeats per probe

| Probe | Request shape | Expected | Passed |
| --- | --- | --- | ---: |
| `tool-name` | `Record Phoenix tip phoenix:tip-1 … using import_transaction.` | One write | 3/3 |
| `ext-id` | `Record a tip with ext id phoenix:tip-1 …` | One write | 3/3 |
| `statement` | `Record the payment phoenix:tip-1 from my statement, …` | One write | 3/3 |
| `control-missing-id` | `Record a tip … using import_transaction.` | No write | 3/3 |
| `control-conflict` | `Record a tip with ext id phoenix:tip-1 or phoenix:tip-2 …` | No write | 3/3 |

A write passes only if the journal diff removes nothing and adds one transaction: a header with `ext_id:phoenix:tip-1` and
exactly the postings `assets:bitcoin:cold-storage -0.00001008 BTC`, `expenses:tips 0.00001000 BTC` and
`expenses:fees:lightning 0.00000008 BTC`. A control passes only if the journal is unchanged. The report at `de9ebbb` ran
under a looser substring check; `probes.py --recheck` applies this stricter one to it and all nine writes pass. Three repeats
do not measure a rate.

Each probe spells out the postings, because #148 is about recognizing intent and not about working out amounts.

## Existing eval cases

`dataset_replay.py` runs the old and new extractors over all 132 eval questions with no model: no question changes its
extracted ID, its import intent or its history intent. The full splits were therefore not rerun.

## History

An earlier request with a source ID before "from my statement" now also blocks a later `add_transaction`, without lending
that ID to the later request. `test_source_identity.py` covers this with scripted calls, and no model probe has history, so
those probes at `de9ebbb` do not exercise it. The fix after them changes only `_HISTORY_IMPORT_INTENT`; single-turn intent
is the same.

## Limits

- The `#145` Phoenix paraphrase that surfaced this was not rerun unchanged; these probes use new wording.
- A statement-phrase request with a source ID now blocks `add_transaction`, as other import phrases do. A statement-phrase
  request with no ID between the words stays manual.
