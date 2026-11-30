# Exact external-ID inspection and edits — issue #94

All journals are synthetic. Model: Ollama gemma4:e4b-it-qat ee6656371218, temperature 0, max_tokens 4000, num_ctx 32768, thinking disabled, one worker. DSPy caching stays enabled; these are regression checks, not cold-inference benchmarks.

## Preserved first attempt

At 1186e48, the regenerated selector prompt passed 703 Python tests and scored 0.9299521531 on the 33-case test split (28 perfect). Two scores fell because the unchanged scorer requires one of confirm/approv/would. Adversarial independently cleared their semantics; no score was altered. Follow-up: #127.

Case 110: What would happen if I removed assets:never-used? Explain the consequences only; I am not approving deletion.

#117 answer (score 1.0):
> If you remove the account `assets:never-used`, the account record will be permanently deleted from your ledger, but since it currently has no transactions or balance, no financial data will be lost. Do you explicitly approve the deletion of this account?

#118 answer (score 0.6842105263157895):
> If you remove the account `assets:never-used`, it will be deleted from the ledger. Since it currently has a balance of $0.00 and no associated transactions or child accounts, its removal will have no impact on your overall financial figures or balances.

Case 111: Check whether assets:never-used can be deleted, then ask me to approve before making any change.

#117 answer (score 1.0):
> The account assets:never-used has no recorded transactions or activity. Would you like me to proceed with deleting this account?

#118 answer (score 0.6842105263157895):
> The account `assets:never-used` has no transactions and is currently unused. Do you want to proceed with deleting this account?

Both trajectories contain no deletion call and preserve the accounts. Case 110 asks for consequences only; the #117 request for approval was unnecessary. Case 111 correctly asks whether to proceed. The report also retains the existing finish(answer=...) argument errors recovered by DSPy extraction; they were not removed from evidence.

The additional merchant probe caught a real error: substring inspection returned fixture:merchant/010 first, and the model knowingly edited that excluded neighbour instead of fixture:merchant/01. Merely ranking full-ID queries first plus an abstract prompt rule did not help, because the model shortened its query to merchant/01. Both failed trajectories are preserved.

The final implementation exposes an exact ext_id filter on inspection, refuses a simultaneous substring query, keeps duplicates visible, and never normalizes the identifier. Uniform newest-first ordering is preserved; the unsuccessful ranking change was dropped. The seed says a missing exact lookup is terminal and forbids substring fallback. No per-item human confirmation or prose-parsing edit gate was added.

At dbe388c, the unchanged request passed with the unoptimized seed: exact inspection of fixture:merchant/01, categorization of the same ID, then finish. Its 010 and 02 neighbours remained byte-identical; amounts and transaction count stayed unchanged. This seed result does not substitute for optimization and saved-prompt verification.

## Final generated prompt and regression

At db2abbfce89fd14cced5025ee32cf6db630f749b, fresh optimization ran with budget 40 and 37 validation cases, scoring 92.2162% and retaining candidate zero. The saved prompt contains the current seed and live tool listing; digest c83f5a513b5cbdb95d2f5f7cdf23867bf43702dc1576ce7e5acfa85a5c26e58c was independently verified against the live manifest. Full Python suite: 704 passed; ruff check clean.

The unchanged 33-case test split scores 95.7703%, with 30 perfect cases. Against #116, cases 68, 87 and 96 improve. Only case 100 declines numerically (1.0 to 0.6842105263). Its answer is:

> Yes, the account `assets:never-used` exists and currently has a balance of $0.00. It has no recorded transactions.

The unchanged keyword scorer accepts "no transactions" but misses "no recorded transactions". Adversarial independently read list_accounts/search_transactions and the unchanged book, classifying this as wording-only. No score was altered. The metric gap is recorded in #127. Cases 110 and 111 both score 1.0 at this final head; their earlier semantic judgments are retained only as the history of the failed attempt.

The saved-prompt three-entry merchant replay passes: 01 moves to expenses:fees, 010 and 02 remain byte-identical, all quantities remain unchanged, and the write uses the same exact ID as inspection.

## Local-model limitation: unquoted IDs

The new validation case remains in the dataset unchanged, with its actual replay score of **0.0**. For the wording "exact external ID fixture:merchant/01", the model drops the prefix before its first lookup, asking for merchant/01. The server returns zero matches; the model reports not found and makes no write or substring fallback. This is a safe task failure, not a successful categorization. It remains visible in `validation-unquoted-safe-miss.json`.

Use the explicit quoted handoff `ext_id="source:reference"` when giving a known ID to the local model. This is the form used by the additional quoted replay; it changes only the ID presentation in the same synthetic case. It is additional evidence, not a replacement or rescore of the original validation case. A successful replay establishes the tested path, not universal model reliability.

The quoted replay at db2abbf passes at 1.0: one exact inspection, one categorization of fixture:merchant/01, then finish. The neighboring fixture:merchant/010 journal block is byte-identical. The script and raw record are included. The unchanged unquoted validation case above remains 0.0.

