#!/bin/sh
# Run from an authenticated release download; verifies all files before importing.
# Usage: sh install-mcp-nix.sh /path/to/bundle
# TALLY_MCP_PREFIX optionally changes ~/.local/share/tally/mcp.
set -eu
fail() { printf 'error: %s\n' "$*" >&2; exit 1; }
[ -f /etc/NIXOS ] && [ "$(uname -m)" = x86_64 ] || fail 'this bundle supports NixOS x86_64 only; see deploy/MCP_RELEASE.md for other platforms'
command -v nix-store >/dev/null || fail 'Nix is required'
bundle=$(cd "${1:-.}" && pwd)
cd "$bundle"
sha256sum --check --strict SHA256SUMS || fail 'release checksum verification failed; download the matching assets again'
tag=$(cat release-tag)
printf '%s\n' "$tag" | grep -Eq '^v0\.[0-9]+\.[0-9]+-alpha\.[1-9][0-9]*$' || fail 'invalid release tag'
store=$(cat mcp-store-path)
printf '%s\n' "$store" | grep -Eq '^/nix/store/[0-9a-z]{32}-tally-agent$' || fail 'invalid adapter store path'
archive="tally-mcp-$tag-x86_64-linux.nar.gz"
[ -f "$archive" ] || fail 'missing closure archive'
prefix=${TALLY_MCP_PREFIX:-"$HOME/.local/share/tally/mcp"}
case "$prefix" in /*) ;; *) fail 'TALLY_MCP_PREFIX must be absolute' ;; esac
# Import as a trusted local administrator. No permanent cache key or signature-policy change.
# Decompress first so an upstream gzip error cannot be hidden by a successful import.
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT HUP INT TERM
gzip -dc "$archive" > "$tmp/closure.nar"
if [ "$(id -u)" = 0 ]; then
    nix-store --import < "$tmp/closure.nar" >/dev/null
else
    sudo nix-store --import < "$tmp/closure.nar" >/dev/null
fi
expected=$(printf '%s' "$tag" | sed 's/^v//; s/-alpha\./a/')
[ "$("$store/bin/tally-agent" --version)" = "tally-agent $expected" ] || fail 'installed version differs from release'
"$store/bin/tally-agent" mcp --help >/dev/null
mkdir -p "$prefix/releases" "$prefix/bin"
release_root="$prefix/releases/$tag"
if [ -e "$release_root" ]; then
    [ "$(readlink "$release_root")" = "$store" ] || fail 'this tag already points at a different store path; refusing replacement'
else
    nix-store --option substituters '' --option max-jobs 0 --add-root "$release_root" --realise "$store" >/dev/null
fi
ln -sfn "$release_root/bin/tally-agent" "$prefix/bin/tally-agent"
printf 'Installed %s\nMCP command: %s/bin/tally-agent\nUse args ["mcp"] and a dedicated Settings → Agent connections credential.\n' "$tag" "$prefix"
