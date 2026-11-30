# Navigation performance

Issue #63 reported that Activity, Balances, Books and account details slowed with the selected book's total
size, including accounts with only a few transactions. People and Settings stayed quick.

The UI now reuses derived ledger reads from a disposable process cache. Cache keys include the resolved journal
path, a SHA-256 of the journal and every supported include's complete contents/path, the ledger's effective date
and the current date. A change to transactions, declarations, prices or includes changes the key immediately.
Only explicit `.journal` includes within the book are supported for caching; globs, format prefixes, quoted
paths, symlinks, missing files and complex dependencies fall back to uncached computation. Failed computations
are never stored. Cache misses hold a shared `.tally.lock` across fingerprinting, computation and storage,
coordinating with JournalWriter's exclusive lock through validation and rollback. This prevents caching a
temporary write even when rollback restores the original fingerprint. Hits remain lock-free. A changed
fingerprint after computation also prevents storage; external writers must respect the journal lock for
concurrent reads to be consistent. If the lock file cannot be opened, reads bypass caching.
Shared locks can delay a sync import or edit while cold reads complete; `flock` does not prioritize waiting
writers. Large books under concurrent cold navigation may therefore hold a writer for several seconds.

The cache holds at most 128 entries and 8 MiB of serialized payloads per server process. Cached values are
deserialized for each caller, so view construction cannot mutate shared results. It is not a second database,
an HTTP response cache or a time-based freshness window. Authentication, book lists, manual-account mappings,
feed status, reconciliation alerts and Git metadata are still read live. Writer checks and agent APIs bypass it.

Books obtains transaction count/date range from `hledger stats` and falls back to the prior transaction read
if it cannot parse that version's summary. Filtered counts, including uncategorized transactions, use the
transaction query because `stats` does not filter its transaction count. Books reads prices together instead of repeating the command per
commodity. Activity combines income/spending balance reads, and Balances shares native/USD holding rows with
account detail pages. Cached transaction pages retain only the displayed rows and total count.

Responses under `/b/` include `Server-Timing: app;dur=...` so browser developer tools can separate server
processing from network and rendering. There is no framework migration or client-side navigation change.

The [recorded synthetic measurements and browser checks](../packages/tally-server/perf-evidence/navigation/README.md)
show repeat responses falling from 1.2–3.4 seconds to 8–42 ms on a 10,003-transaction fixture. First visits
remain slower; these are local measurements, not production timing guarantees.

## Reproduce

Run from the checkout with its isolated dependencies:

```sh
uv run python packages/tally-server/scripts/benchmark_navigation.py --output navigation.json
```

The benchmark generates synthetic books through JournalWriter, then requests authenticated pages with
TestClient. It records cold responses and three warm repetitions, ledger commands and output size, transaction
decoding and template rendering. It identifies the checkout HEAD before and after. These measurements exclude
network latency and browser rendering. Use the browser's Navigation Timing and Server-Timing for those separately.

First reads after edits, restarts or eviction still perform ledger work. Large books may therefore have slower
cold navigation. Unsupported include formats deliberately receive no cache benefit. Production timing remains
deployment/hardware/network dependent.
