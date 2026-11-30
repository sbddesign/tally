# Unquoted source-ID evidence (#135 / PR #144)

At `e3729eb`, the inclusive-fee and exclusive-fee import requests both score1 with an unquoted ext_id assignment. Each creates exactly one transaction with the complete expected posting multiset and the exact supplied ID. The report retains the original quoted dataset question, the diagnostic unquoted question, the complete journals, actual imported postings, raw answer and full trajectory. Only the assignment quoting changed; the original failed evidence from #123 remains untouched.

These are explicit unquoted variants, not claimed to be unchanged dataset questions. The same normal source-ID guard remains in effect, including mismatch latching. Full agent tests at the implementation head passed194 cases, covering malformed values, punctuation ambiguity, conflicting assignments, nested quoted text, forwarding and refused retries. Adversarial code review is clear.

Model: Ollama gemma4:e4b-it-qat, temperature0, max_tokens4000, thinking off. The serial runner explicitly set context32768; both DSPy caches were disabled by the probe. The time-window audit shows zero provider prompt truncations.

Reproduce: `TALLY_AGENT_NUM_CTX=32768 uv run python packages/tally-agent/eval-evidence/issue-135/run_unquoted_imports.py`.
