# Structured inspection — issue #97

All financial data is synthetic; the harness uses an in-process server and fresh journals. No production book
or financial-provider credential was accessed.

Ollama `gemma4:e4b-it-qat` (`ee6656371218`), temperature 0, max_tokens 4000, 32768 context, thinking disabled,
one worker. DSPy may reuse cached completions; these are regression checks, not cold-inference benchmarks.

```sh
export TALLY_AGENT_PROVIDER=ollama
export TALLY_AGENT_MODEL=gemma4:e4b-it-qat
export TALLY_AGENT_API_BASE=http://127.0.0.1:11434
export TALLY_AGENT_TEMPERATURE=0
export TALLY_AGENT_MAX_TOKENS=4000
export TALLY_AGENT_NUM_CTX=32768
export TALLY_AGENT_THINK=0
uv run tally-agent optimize --budget 40 --threads 1
uv run tally-agent eval --split test --threads 1
```

Optimization at `5fcec93` used 46 train and 35 validation cases. It retained candidate zero and wrote a prompt
byte-for-byte identical to the original shipped prompt. Its validation score was 90.9714%; no optimization gain
is claimed. The two added cases were subsequently moved after the existing cases to preserve their numeric IDs.
`optimization-summary.json` records the prompt digest and configuration.

`test-regression.json` is the final code check at `48a9f66`, after Adversarial's amountless-posting and decimal
validation fixes. All 33 original test questions have **exactly the same per-question scores** as
`../issue-72/first-regression.json`: 90.0606%, 29/33 perfect. The four existing misses remain: forecast price-refresh
selection (#100), unsupported feed connection, Bitcoin setup handoff and missing manual-account import handling.
This result does not close those issues or establish arbitrary unattended-import correctness.

`inspection-probes.json` records the two new questions at `df87252`. Both score 1.0: the model reports the Amazon
posting as +67.99 to expenses:household and -67.99 to liabilities:credit-card:visa in `$`, and reports the missing
external ID/statement descriptor as absent. The recorded answer was also inspected against each account; the
generic substring scorer alone cannot distinguish a positive amount from the same digits inside a negative amount.
Core tests assert complete structured outputs separately, including twelve-decimal quantities, amounts beyond
binary-float integer precision, inferred mixed currencies, virtual postings, ambiguous tags and amountless entries.

The final review fix adds null/error metadata without changing the tool manifest or saved prompt. Unsupported
structured joins leave that transaction's raw entry available; callers must not invent missing structured values.
