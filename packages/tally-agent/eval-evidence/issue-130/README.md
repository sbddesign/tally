# Spending percentage evidence (#130 / PR #143)

The unchanged dining question (case54) scores1 at `bf794e5`: the model reports46% of $4,235.21 total spending after calling spending_by_category with category=dining. Both the raw tool output and final answer are retained in dining.json. The journal is unchanged. No tool signature, description or saved prompt was changed by this fix.

Configuration: Ollama gemma4:e4b-it-qat, temperature0, context32768, max_tokens4000, thinking off; memory/disk caching disabled. The log audit reports zero provider truncations. Earlier failures remain in issue-110/train.json and issue-128/train-16k.json. The full core package has173 passing tests, including another expense category in the denominator, no matches and zero totals. Adversarial code review is clear.

Reproduce: `TALLY_AGENT_NUM_CTX=32768 uv run python packages/tally-agent/eval-evidence/issue-129/run_cases.py --ids 54 --out /tmp/tally-dining-evidence`.
