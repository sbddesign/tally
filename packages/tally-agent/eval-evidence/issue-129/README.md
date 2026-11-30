# Literal multiword search evidence (#129 / PR #142)

At `91cb640`, the unchanged dataset cases39 and77 both score1 with the saved prompt, caches disabled, Ollama gemma4:e4b-it-qat, temperature0, context32768, max_tokens4000 and thinking off. The raw report records configuration and complete trajectories. Ollama logged zero prompt truncations in the run window.

The lookup correctly answers $212.45 for the May Home Depot purchase. The categorization case inspects and edits the existing transaction; its recorded postings now contain expenses:electronics, with the transaction count unchanged. The original failure is retained in issue-128/train-16k.json and the older issue-110/train.json (the latter uses the same32k setting). No question or prompt was changed to compensate for incorrect tool output.

The full core package has171 passing tests covering multiword and single-word searches, literal punctuation/operators, account fallback, empty queries and period bounds. Adversarial reviewed the backend change without blocking findings. Final-head CI is linked in the PR.

Reproduce: `TALLY_AGENT_NUM_CTX=32768 uv run python packages/tally-agent/eval-evidence/issue-129/run_cases.py --ids 39,77 --out /tmp/tally-search-evidence`.
