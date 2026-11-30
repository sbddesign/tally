# Version-pinned NixOS installation

These examples target **v0.1.0-alpha.6**. Confirm it is published and verified in
[GitHub Releases](https://github.com/sbddesign/tally/releases)
before using the tag; preparing a candidate does not publish it.
Read its [release notes](../docs/releases/v0.1.0-alpha.6.md) before installing.
Alpha versions can break compatibility. Back up before upgrading.

## Prerequisites and support

- A NixOS x86_64-linux host and an x86_64-linux build/evaluation machine with
  flakes enabled (`experimental-features = nix-command flakes`). Building on
  the server itself is the simplest path. A Mac needs an explicit Linux builder;
  the remote-deploy example below does not turn a Mac into one.
- HTTPS access to github.com from the evaluating machine. Verify with
  `git ls-remote https://github.com/sbddesign/tally refs/tags/v0.1.0-alpha.6` before deploying.
- Network access to the public inputs locked by `flake.lock`, Python dependencies
  and Nix caches/build sources for the server. The separate prebuilt MCP bundle
  includes the client runtime; it does not include a prebuilt server.
- Tailscale for remote browser access, or use an SSH tunnel to localhost. The
  module does not enroll the machine into your tailnet for you.

x86_64-linux is the release CI/VM target. Other declared outputs (aarch64-linux,
aarch64-darwin, x86_64-darwin) are not release-verified. No hosted binary cache or
standalone MCP binary is required. The server closure includes Python, hledger
and Git; Ollama is not required for server or MCP operation.

## 1. Pin the source

In your existing host configuration flake (retain your own hardware configuration
and system state version):

```nix
{
  inputs = {
    nixpkgs.url = "github:nixos/nixpkgs/nixos-unstable";
    tally.url = "git+https://github.com/sbddesign/tally?ref=refs/tags/v0.1.0-alpha.6";
    # Keep tally's own locked nixpkgs. Overriding it changes the tested dependency set.
  };
  outputs = { nixpkgs, tally, ... }: {
    nixosConfigurations.homeserver = nixpkgs.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [ tally.nixosModules.tally ./hosts/homeserver.nix ];
    };
  };
}
```

For an explicit commit pin, append `&rev=<full-40-character-commit>` to the tag URL
(before `#tally-agent` if building the client from source). Use the exact release
commit recorded by the publication workflow and in its release body marker.
Run `nix flake lock`, check tally's locked
revision against that commit, and commit your configuration's lockfile. Without
an explicit `rev`, Nix 2.19.2 records the annotated tag object's ID instead;
dereference that object with `git rev-parse '<locked-rev>^{commit}'` in a checkout
containing the fetched tag before comparing it with the release commit.
Both URL forms resolve to the same source. The `refs/tags/` prefix is required by the Git fetcher;
a bare tag name can be interpreted as a branch. Never put credentials
in a flake URL, Nix expression or version-controlled file: the Nix store is readable.
A source archive also works: run
`gh release download v0.1.0-alpha.6 --repo sbddesign/tally --archive tar.gz`,
extract it, and build with `nix build /absolute/path/to/extracted-source#tally-server`.
Keep that source directory if using it as a local flake input.

## 2. Configure and create the secret before first activation

```nix
# hosts/homeserver.nix (in addition to your existing host configuration)
{
  services.tailscale.enable = true;
  services.tally = {
    enable = true;
    environmentFile = "/etc/tally/secret.env";
    scheduler = "off";  # opt into daily@06:30 UTC after reviewing your feeds
    bind = "127.0.0.1:8420";
    openFirewallOn = [ ];
    publicUrl = "https://homeserver.<tailnet>.ts.net";
  };
}
```

Set `publicUrl` to your actual HTTPS origin, or omit it for localhost/shared-token
use. Passkeys bind to that origin. `extraEnvironment` is public configuration;
put tokens, provider credentials and other secrets only in the environment file
or the application's protected secrets directory.

Create the secret outside the service's StateDirectory, owned by **root**.
The `tally` service user does not exist yet; activation creates it and systemd
creates its data directory. Keeping the secret outside that directory also avoids
systemd's recursive ownership adjustment on first start. Systemd reads the
root-only environment file before switching users.

```sh
sudo install -d -m 0755 /etc/tally
sudo sh -c 'set -eu; test ! -e /etc/tally/secret.env; umask 077; printf "TALLY_API_TOKEN=%s\n" "$(openssl rand -hex 32)" > /etc/tally/secret.env'
```

This deliberately refuses to overwrite an existing token. Manage this file with
sops-nix/agenix instead if that is your existing practice. Do not paste its value
into logs or issues. Retrieve it privately when signing in as the operator.

## 3. Build, start and open the browser

On the NixOS host, from your configuration directory:

```sh
sudo nixos-rebuild switch --flake .#homeserver
systemctl status tally
journalctl -u tally --no-pager -n 50
curl -fsS http://127.0.0.1:8420/healthz
```

Alternatively, evaluate/build on another Linux machine and use `nixos-rebuild switch --flake .#homeserver --target-host root@homeserver`.
That host only receives the closure and does not need GitHub credentials. Provision
the secret on the target before this first activation.

Enroll Tailscale (`sudo tailscale up`) and enable the HTTPS proxy:

```sh
sudo tailscale serve --bg --https=443 http://127.0.0.1:8420
```

Open your configured HTTPS URL, sign in with the operator token, select the
initial book and inspect Balances. Create a disposable account/transaction if
smoke-testing, then verify it through the API and journal. Invite household
members from People. Without Tailscale, use
`ssh -L 8420:127.0.0.1:8420 user@homeserver` and open `http://localhost:8420`.
Localhost access works with the shared token; configure a stable HTTPS origin for
remote passkeys. This guide binds only loopback; firewall assumptions elsewhere
on the host cannot expose port 8420 on the LAN.

The release VM test uses synthetic data and token: fresh state, startup, missing
API auth refusal, authenticated API writes/reads, form login via a curl cookie jar and book
HTML, service restart and journal validation. It does not verify your tailnet,
provider credentials, hardware passkeys or existing data migration.

## 4. Persistent data and coherent backup

The default data root is `/var/lib/tally`: `journal/`, `books/` (registry and
additional books), `tally.db`, `secrets/`, `inbox/` and optional `dist/`. Back up `/etc/tally/secret.env` separately with that state.
The database contains non-rebuildable users, passkeys, agent credentials and
account destinations as well as rebuildable sync state. A journal Git push
alone is not a complete backup. Include every externally registered journal and
any overridden `TALLY_BOOKS_DIR`, inbox, database or secret paths too.

For a coherent backup, stop the service and all other processes that can write
these books, then archive the full state. For default paths:

```sh
sudo systemctl stop tally
# Confirm it is inactive and no external writer is active before copying.
sudo systemctl is-active tally  # expected: inactive (nonzero exit)
sudo sh -c 'set -eu; umask 077; test ! -e /root/tally-before-upgrade.tar.gz; tar --acls --xattrs -C / -czf /root/tally-before-upgrade.tar.gz var/lib/tally etc/tally/secret.env'
sudo systemctl start tally
```

Use a unique backup filename for each upgrade; the example path must not overwrite
an earlier backup. Include SQLite WAL/SHM files if present by copying the whole
directory. Store backups privately/encrypted and test restoring to a disposable
host. For moving data, stop both source and destination writers, copy a coherent
backup, preserve paths in the registry and ownership, and keep environment files
root-only. Do not recursively chown secrets to make an unrelated permission error
go away. The service journal files should be writable by `tally`.

## 5. Upgrade and recover

Read the new release's migration and breaking-change notes first; take the backup
above. Change the input tag, run `nix flake update tally`, inspect/commit the lock
revision and rebuild. Check startup logs, health version, sign-in, book selection
and expected balances before reenabling scheduled syncs. `scheduler = "daily@06:30"`
also refreshes daily BTC/USD prices; choose it intentionally.

A NixOS software rollback (`sudo nixos-rebuild switch --rollback`) selects the old
binary/dependencies; it **does not roll back application data**. Across an
incompatible migration, stop tally, preserve the failed state separately, select
the old configuration without starting it against new data (for example restore
on a separate host), restore the matching whole-state backup at its recorded
paths, then start that version and verify. Do not overlay an old database onto
new journals or rebuild the index as a substitute for recovering identity data.

The existing multiple-books migration writes `tally.db.pre-books.bak` and
registers the original journal; that database-only file is not a coherent backup
of the installation. See README's migration notes. Alpha.2 adds the
`feed_retirements` and `statement_imports` tables on database open. Alpha.3 adds
`sync_runs.warning_groups` and the `feed_warning_reviews` table. Include this
lifecycle/history metadata in backups; older software does not understand it.

## 6. MCP and separately served clients

For alpha.6, use the [closure installation guide](MCP_RELEASE.md) to download the
published runtime and avoid building on the client. If deliberately building
from source instead, use the same tag as the server:

```sh
nix profile install 'git+https://github.com/sbddesign/tally?ref=refs/tags/v0.1.0-alpha.6#tally-agent'
tally-agent --version  # tally-agent 0.1.0a6
```

Create a dedicated connection in **Settings → Agent connections** and use its
one-time JSON configuration with the absolute installed `tally-agent` path and
`args: ["mcp"]`. The supplied `TALLY_URL`, dedicated `TALLY_API_TOKEN`, and
optional `TALLY_BOOK` go in the MCP host's private configuration. MCP needs no
Ollama model, local journal or hledger. The current package still includes DSPy
as a dependency. The release workflow installs the downloaded runtime on a fresh
NixOS client and tests the MCP stdio entrypoint against a matching real server
with disposable books and a dedicated scoped credential.

The Settings shell installer instead uses `/var/lib/tally/dist/`. That directory
is deployment state and server upgrades do not update it. Use the pinned Nix
adapter above until the operator deliberately rebuilds/publishes clients from
the matching tag. See [RELEASING.md](RELEASING.md) and [MCP distribution](MCP_RELEASE.md) for the explicit
refresh procedure; server upgrades alone never update served clients.
