# Prebuilt MCP for NixOS

This distribution path is prepared for **v0.1.0-alpha.6**. Check GitHub Releases
for publication and successful downloaded-asset verification before installing.
Alpha.1 remains a source release; it has no prebuilt MCP assets.
PR/Actions artifacts are validation candidates, not published releases.

## Choice and support

| Approach | Runtime and installation | Maintenance |
|---|---|---|
| Existing wheel + managed Python | Python 3.12+, PyPI dependencies and a NixOS-compatible Python; generic downloaded Python is not a reliable NixOS default | Small artifact, but recipients still resolve dependencies and need a suitable interpreter |
| Release-pinned Nix package + hosted cache | Nix, reachable cache, configured signing key and private-cache access | Good incremental downloads; adds hosted infrastructure, credentials and availability obligations |
| **Exported Nix closure (selected)** | Existing NixOS x86_64 host; administrator imports the complete Python/runtime closure, then the user registers a GC root | Larger per-release download, but no recipient build, dependency resolution, cache service or checkout |
| Bundled executable | Separate bundler plus a verified Linux loader/library strategy for NixOS | More packaging machinery and target-specific testing; not needed for this delivery |

Only **NixOS x86_64-linux** is targeted by the artifact and fresh-client VM test.
aarch64 Linux and both macOS architectures have no prebuilt support claim.
The existing source flake remains available for experimentation on those systems.
The installer refuses unsupported systems before changing anything.

The closure includes Python and the existing tally-agent dependencies, including
DSPy. MCP does not launch a model, Ollama, Rust TUI, hledger or a local ledger.
Splitting DSPy into an optional dependency could reduce size, but changes the
existing package contract; it is deferred. No agent tool or prompt contract changes.

Nix documents [runtime closure queries](https://nix.dev/manual/nix/2.35/command-ref/nix-store/query)
and [export](https://nix.dev/manual/nix/2.34/command-ref/nix-store/export.html)/
[import](https://releases.nixos.org/nix/nix-2.30.1/manual/command-ref/nix-store/import.html).
We export output paths and their runtime dependencies, not build derivations.

## Download and install

Use the **same published tag as the server**, replacing the example candidate
below with a release whose Assets include the MCP bundle. The repository is
public, so no GitHub token is needed; never place one in a URL, Nix expression
or MCP configuration. You can download on another machine and copy the entire
bundle directory to the NixOS client. No GitHub credential is needed at runtime.

```sh
TAG=v0.1.0-alpha.6  # confirm this release exists and includes the verified bundle
mkdir "tally-mcp-$TAG"
gh release download "$TAG" --repo sbddesign/tally --dir "tally-mcp-$TAG"
cd "tally-mcp-$TAG"
sha256sum --check --strict SHA256SUMS
cat mcp-release.json
sh install-mcp-nix.sh .
"$HOME/.local/share/tally/mcp/bin/tally-agent" --version
```

Review the release's commit and notes before installation. SHA-256 detects file
corruption; the authenticated GitHub release is the trust source, not an
independent signature. The installer verifies assets before import. It uses
`sudo nix-store --import` for the unsigned local export, without changing Nix's
signature requirements or adding a trusted cache key. Allow disk space for both
the compressed download and uncompressed runtime export during installation.
The release metadata records compressed artifact size in the build log; inspect
GitHub's asset size before downloading.

The command is installed under `~/.local/share/tally/mcp/bin/tally-agent` and
protected from garbage collection by a per-release root under `releases/`.
Set an absolute `TALLY_MCP_PREFIX` before running the installer to use another
location. It never asks for an accounting credential or modifies chat settings.
The adapter's exported Python is used regardless of your shell's Python.

## Configure your MCP host

Create a dedicated credential in **Settings → Agent connections**, preferably
limited to the intended books. Put it in the agent process's private config file,
`$XDG_CONFIG_HOME/tally/env` (default `~/.config/tally/env`), so MCP and direct CLI
calls use the same credential without extracting it from a host's configuration.
Use a separate OS account or private XDG config directory if your personal tally
client uses a different credential. Do not overwrite a personal config with an agent token.

The operator provisions this file once; agents never need a token-returning tool:

```dotenv
TALLY_URL=https://YOUR_TALLY_SERVER
TALLY_API_TOKEN=YOUR_DEDICATED_AGENT_CREDENTIAL
TALLY_BOOK=default
```

Keep the directory private (mode 700) and the file owner-readable only (mode 600).
These are literal KEY=VALUE lines, not a shell script. Existing environment values
win over the file; explicit CLI `--url`, `--token` and `--book` win over both.
Do not put real tokens in commands, source control, chat, or tool results.

Use the absolute installed command; MCP hosts need not expand `~` or shell variables.
The host only needs the private config directory's location when using an isolated one:

```json
{
  "mcpServers": {
    "tally": {
      "command": "/home/YOUR_USER/.local/share/tally/mcp/bin/tally-agent",
      "args": ["mcp"],
      "env": {
        "XDG_CONFIG_HOME": "/home/YOUR_USER/.config/tally-agent-workflows"
      }
    }
  }
}
```

For this example the file is `/home/YOUR_USER/.config/tally-agent-workflows/tally/env`.
Omit `env` when using the default config directory. Use your actual book ID or omit
`TALLY_BOOK` for discovery. Restart the host, discover tools, call `list_books`, then
`list_accounts` for the intended book. MCP refuses operator/personal credentials;
the server enforces the dedicated credential's scope on every request.

The same installed binary also supports `tally-agent --book ID tool` for discovery
and direct calls without a model. See [direct CLI workflows](../README.md#direct-tool-calls-without-a-model).
When a direct call loads its token from the config file, it prints the authenticated
principal to stderr before executing, keeping JSON results on stdout and the token private.

## Upgrade and rollback

Download the matching next server release into a new directory and rerun its
installer. Restart the MCP host. Alpha protocol compatibility is only supported
for matching server/client releases; a version warning is not compatibility proof.
Previous release roots stay available. To roll back, restore the matching server
version/data as its release instructions require, then rerun the earlier bundle's
installer and restart the MCP host. Reinstalling the same tag is idempotent and
refuses to replace it with a different store output. Remove old release root
symlinks only when you no longer need their rollback versions; normal Nix garbage
collection can then reclaim unused paths. This does not alter server data.

## Settings installer and deployment state

The Nix closure installer is a separate path from the generic Settings shell
installer. Settings still obtains its wheel and installer from the server's
mutable `TALLY_DIST_DIR` (normally `/var/lib/tally/dist`). Upgrading the server
alone **does not update that directory**. NixOS recipients should use the closure
instructions above and substitute the installed path in Settings' JSON.

For operators also offering the generic wheel/TUI installer, check out the same
release tag and run `make publish VERSION=<tag>` on the appropriate client build
machine, with `TALLY_HOST` configured privately. This replaces the served dist;
confirm `/dist/manifest.json` records exactly that tag and compare `/healthz`'s
PEP 440 version (for example `v0.1.0-alpha.6` corresponds to `0.1.0a6`). Test
`/install.sh?mcp=1` after publishing. `make release` builds the host TUI target only;
do not imply it produces other platform binaries. If you cannot refresh clients,
remove the stale served dist from the active deployment and direct users to the
matching GitHub closure; do not leave Settings advertising an older installer.
No repository credential belongs in the public dist directory.

## Build, verify and publish

`mcp-artifact.yml` checks out the exact requested commit, builds `.#tally-agent`,
exports the complete runtime with `deploy/build_mcp_bundle.py`, and records the
commit, release tag, system and output path. Every asset has a SHA-256 entry.
The output directory must be new, preventing stale files from joining the bundle.

The NixOS driver boots **separate server and client VMs**. The client starts without
the adapter, source checkout, compiler, uv, Cargo, or Ollama; it has stdlib Python
only for the test probe. Substituters and builds are disabled. It installs the
actual exported bundle as a normal user, checks a second installation, GC roots
and corrupted-download refusal, creates a dedicated scoped credential through
the real server's browser routes, then exercises stdio MCP initialization, discovery
and an authenticated account read. All data and credentials are disposable.
This verifies packaging and server integration, not a third-party host's GUI.

The release workflow attaches the **already-tested assets**, verifies their exact
commit/tag, and fails rather than replacing an existing release with different
bytes. After publication it downloads the real assets and reruns the fresh-client
VM check against a server built from the published source. A successful PR check
is not proof of published delivery. Record both workflow URLs and the release URL
in #87; close it only after actual published-asset installation passes and the
intended recipient's private-repo access is accounted for.

Local reproduction on an x86_64 Linux builder with KVM (put the state directory
on disk, not the small `/run/user` tmpfs; allow several GB for VM images):

```sh
nix build .#tally-agent --out-link mcp-result
python3 deploy/build_mcp_bundle.py --package mcp-result --output /tmp/tally-mcp-bundle --revision "$(git rev-parse HEAD)"
nix build .#checks.x86_64-linux.mcp-install-driver --out-link mcp-driver
mkdir -m 700 /tmp/tally-mcp-state
XDG_RUNTIME_DIR=/tmp/tally-mcp-state TALLY_MCP_BUNDLE=/tmp/tally-mcp-bundle ./mcp-driver/bin/nixos-test-driver
```

Never attach new builds to alpha.1 or move its tag. Follow [RELEASING.md](RELEASING.md)
to prepare and review the next candidate; this packaging change does not itself
authorize publication.
