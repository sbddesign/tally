# Transaction discovery — issues #93 and #95

Synthetic journals only. Ollama `gemma4:e4b-it-qat` (`ee6656371218`), temperature 0,
max_tokens 4000, num_ctx 32768, think 0, one worker. DSPy caching remains enabled;
these are regression results, not cold inference benchmarks.

The tool contract was regenerated with `tally-agent optimize --budget 40 --threads 1`.
Each retry archived prior GEPA state first. The final optimization at bca1b81 retained
candidate zero at 90.9714% validation, producing prompt commit 0bc6d38. Full model
checks used `tally-agent eval --split test --threads 1`.

All failed candidates are retained: the first prompt traded a deletion regression
for a forecast improvement; the deletion-hardened prompt then used unit price instead
of holdings value in a ratio; the ratio-hardened prompt passed those cases but truncated
a revision in case 102 and could not recover. The final code at a8881bd makes the stale
revision error explicitly instruct clearing expected_revision when restarting at offset 0.
Strict revision validation is unchanged; the final prompt is unchanged from 0bc6d38.

`final-test.json`: 93.0909%, 30/33 perfect. Compared question-by-question with
`../issue-97/test-regression.json`, no score declined; only forecast case 68 improved
from 0 to 1. Existing misses remain unsupported feed connection, Bitcoin setup handoff,
and missing manual-account import handling. No broader model-reliability claim is made.

`pagination-probe.json`: 1.0, all nine Netflix matches across offsets 0, 3, 6,
with the first revision pinned across later pages and has_more=false at completion.
Core/agent tests at a8881bd: 212 passed. Adversarial independently checked included-file
revision changes, descriptor commas, exact pagination counts and argument refusal.
The subsequent merge adds only the parent's existing issue-97 evidence.
