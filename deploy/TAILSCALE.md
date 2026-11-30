# Serving tally over Tailscale

tally has no public exposure by design. The server listens on the tailnet
only, and everything (UI and API) additionally requires the shared key or a
person's passkey / personal token.

## Option A — `tailscale serve` with HTTPS (recommended)

Keep `TALLY_HOST_BIND=127.0.0.1` and let Tailscale terminate TLS with a
certificate for the machine's MagicDNS name:

```sh
tailscale serve --bg --https=443 http://127.0.0.1:8420
tailscale serve status
```

```sh
# deploy/.env
TALLY_HOST_BIND=127.0.0.1
TALLY_PUBLIC_URL=https://<machine-name>.<tailnet>.ts.net
```

UI: `https://<machine-name>.<tailnet>.ts.net/`; agent: `TALLY_URL=https://<machine-name>.<tailnet>.ts.net`.

`TALLY_PUBLIC_URL` is what turns passkeys on. WebAuthn binds every passkey to an
origin and a relying-party *host name*, and browsers only offer it on https (or
`localhost`), so this is the address people must open to sign in or accept an
invite. The login page says so if someone arrives at another address.

## Option B — bind to the Tailscale IP (plain http, shared key only)

```sh
tailscale ip -4                 # e.g. 100.101.102.103
# deploy/.env
TALLY_HOST_BIND=100.101.102.103
```

The UI is then `http://100.101.102.103:8420/` (or `http://<machine-name>:8420/`
with MagicDNS) from any device on your tailnet, and the agent uses
`TALLY_URL=http://<machine-name>:8420`. Passkeys cannot work here: an IP address
is not a valid relying party and plain http is not a secure context. Leave
`TALLY_PUBLIC_URL` unset and everyone shares the API key, as before.

## First run

```sh
mkdir -p data/journal && git -C data/journal init          # journal history (optional but recommended)
cp deploy/.env.example deploy/.env && $EDITOR deploy/.env   # set TALLY_API_TOKEN (and TALLY_PUBLIC_URL)
docker compose -f deploy/compose.yml --env-file deploy/.env up -d --build
docker compose -f deploy/compose.yml exec tally tally-server init
# declare the ledger accounts you will link bank feeds to
docker compose -f deploy/compose.yml exec tally tally-server accounts add assets:bank:ally-checking liabilities:credit-card:amex
# SimpleFIN: create an app connection at https://beta-bridge.simplefin.org, copy the setup token, then either
# paste it in the UI (Feeds -> Connect a feed, signed in with the shared key) or claim it here:
docker compose -f deploy/compose.yml exec tally tally-server simplefin claim '<setup token>'
docker compose -f deploy/compose.yml exec tally tally-server sync run simplefin --dry-run
# invite the first person (or do it from People in the UI)
docker compose -f deploy/compose.yml exec tally tally-server users invite 'Their Name'
```

Then open the UI → Feeds → map each discovered account to a ledger
account → Refresh. Backups: `/data` is everything (journal + tally.db + secrets
+ the file inbox). `tally.db` now also holds the people directory (passkey
public keys, invites, hashed tokens), which cannot be rebuilt from the journal.
## Books and backups

The shared token and invited people have access to every book. Browser pages use `/b/{book_id}/…`, so bookmarks and separate tabs
retain their selected book. Use the Book selector or terminal `/book` to switch.

The existing journal remains in place as `default`. Startup backs up legacy SQLite to `$TALLY_DB.pre-books.bak`
and creates `books/registry.json` beside it, unless `TALLY_BOOKS_DIR` overrides the location. Include this directory,
all registered journals, SQLite, secrets and inbox in backups. With the supplied Docker `/data` volume and default
paths, new books are stored under `/data/books`; custom paths need their own persistent mount. Restore missing
journals at their registered paths. Refreshing a shared connection updates every assigned book.
