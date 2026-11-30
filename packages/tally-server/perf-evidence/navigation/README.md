# Navigation evidence — issue #63

These are synthetic local measurements, not production latency or a statistical confidence interval.
The journal fixtures contain 100 or 10,000 purchases across 60 accounts, plus a separate account with three
transactions. All data is generated through JournalWriter; no household data or deployment credentials are used.

`before.json` measures main `5de4c8f12174e12d68660500a86671a5abb23e97`, with the benchmark helper copied into
that checkout without changing application code. `after.json` and `browser.json` measure
`86309d87c96076d0c0cbb270ecf28d1e6f86b132`, including both corrections from adversarial review: filtered
uncategorized counts and writer-compatible locking on cache misses. HEAD was checked before and after each run.
The evidence commit adds documentation and reproduction helpers; it does not change application behavior.

Environment: macOS ARM64, hledger 1.51.2, Python 3.12.9; browser checks use Chrome 152.0.7977.76 and Node 26.7.0.

## Server response measurements

Authenticated TestClient response time in milliseconds, 10,003 total transactions. Warm is the median of
three repeats. “First visit” means the first request to that route in the benchmark sequence, **not** a
fresh process/cache for every route: Activity, Balances, Books, small account, other account, People, Settings.
Shared reads from preceding routes benefit later first visits too.

| Page | Before, warm | After, warm | Before, first visit | After, first visit |
| --- | ---: | ---: | ---: | ---: |
| Activity | 3041.55 | 17.89 | 3078.14 | 2929.15 |
| Balances | 1963.66 | 22.20 | 1874.92 | 1326.11 |
| Books | 3438.19 | 42.36 | 3594.64 | 1684.42 |
| Three-transaction account | 1193.82 | 8.23 | 1131.72 | 467.27 |
| Other account | 1172.58 | 11.06 | 1188.00 | 487.54 |
| People | 1.70 | 1.98 | 11.91 | 12.91 |
| Settings | 1.53 | 1.80 | 1.64 | 1.88 |

After warmup, all these routes launch zero hledger commands. The reports also record subprocess time/output,
transaction decoding and template rendering. The 103-transaction fixture is included in the same JSON files.
The initial implementation's preliminary measurements are not used here because its count/rollback bugs
were subsequently found and fixed.

Reproduce from the repository root using its isolated dependencies:

```sh
uv run python packages/tally-server/scripts/benchmark_navigation.py --output /tmp/navigation.json
```

## Real browser workflow

`browser.json` records seven successful checks on the synthetic large book served by uvicorn:

- Desktop sidebar, active section and account detail navigation.
- Native Back and Forward.
- Book switching preserves the Books section and displays the empty second book.
- Declining the unsaved-form warning keeps the current book and selection.
- A transaction written through the HTTP API appears on the next previously warmed account page.
- The 390px bottom navigation works without horizontal overflow.
- Removing authentication redirects to login even after warming private pages.

On the second desktop cycle, DOMContentLoaded was 16.8–48.1 ms; the associated server timings were
7.36–39.03 ms. These are individual local-loopback observations, with the Python suite also running,
not a production percentile. The mobile Books request occurred after a write and was cold again (1716.6 ms).
Desktop and mobile screenshots were visually inspected; the report retains no screenshot of a journal path.

To reproduce, run the fixture in one terminal from the repository root:

```sh
uv run python packages/tally-server/scripts/serve_navigation_fixture.py
```

Start a separate headless Chrome with `--remote-debugging-port=9447` and a disposable `--user-data-dir`.
Use its printed browser WebSocket URL as the first argument below (Node 22+):

```sh
node packages/tally-server/scripts/probe_navigation_browser.cjs '<browser-websocket-url>' /tmp/navigation-browser.json
```

The probe targets only the synthetic fixture at `127.0.0.1:8437`, writes one synthetic transaction, and saves
the JSON report plus desktop/mobile screenshots. Start a fresh fixture for each run. Stop both processes after use.

## Correctness and limits

At `86309d8`, the complete Python suite passed **544 tests**, and Ruff lint/format checks passed.
Permanent regressions cover filtered attention counts, a real JournalWriter rollback racing a reader,
content changes despite unchanged size/mtime, imports, declarations, prices, nested includes, book/date isolation,
live feed state, auth and bounded/mutation-isolated storage. The rollback regression uses the real writer lock;
direct external writes that ignore `.tally.lock` cannot be serialized by the cache.

First visits after edits, process restarts or eviction still require ledger work; Activity's initial load
remains roughly three seconds in this fixture. Complex include syntax bypasses caching. This work addresses
repeated page navigation and preserves the existing Jinja/htmx navigation. Deployment/network timing and
Stephen's perceived responsiveness still need checking on his normal connection after deployment.
